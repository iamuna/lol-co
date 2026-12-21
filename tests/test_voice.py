import contextlib
import io
import threading
import time
import unittest
from unittest import mock

from coach import voice


class FakeSpeaker:
    """Stands in for the PowerShell process; makes no sound."""
    made = []
    spoken = []
    die_on = set()       # the process dies once while speaking one of these
    fail_start = False
    engine_error = None
    gate = None

    def __init__(self, rate, volume):
        self.rate, self.volume, self.up, self.killed = rate, volume, True, False
        FakeSpeaker.made.append(self)

    def start(self):
        if FakeSpeaker.fail_start:
            raise OSError("no speech engine")

    def alive(self):
        return self.up

    def speak(self, text):
        if FakeSpeaker.gate:
            FakeSpeaker.gate.wait(5)
        if self.killed:
            raise OSError("killed")
        if text in FakeSpeaker.die_on:
            FakeSpeaker.die_on.discard(text)
            self.up = False
            raise OSError("died")
        if FakeSpeaker.engine_error:
            return FakeSpeaker.engine_error
        FakeSpeaker.spoken.append(text)

    def kill(self):
        self.up, self.killed = False, True


class QueueTest(unittest.TestCase):
    def setUp(self):
        for name, value in dict(made=[], spoken=[], die_on=set(), fail_start=False,
                                engine_error=None, gate=None).items():
            setattr(FakeSpeaker, name, value)
        patch = mock.patch.object(voice, "_Speaker", FakeSpeaker)
        patch.start()
        self.addCleanup(patch.stop)

    def voice(self, **kw):
        v = voice.Voice(**kw)
        self.addCleanup(v.close)
        return v

    def busy_voice(self):
        """A voice stuck on a first line until the gate opens."""
        FakeSpeaker.gate = threading.Event()
        v = self.voice()
        v.say("first")
        while not v._busy:
            time.sleep(0.005)
        return v

    def test_urgent_first_then_fifo(self):
        v = self.busy_voice()
        for text, priority in (("c", 3), ("b1", 2), ("a", 1), ("b2", 2)):
            v.say(text, priority)
        FakeSpeaker.gate.set()
        self.assertTrue(v.wait(5))
        self.assertEqual(FakeSpeaker.spoken, ["first", "a", "b1", "b2", "c"])

    def test_expired_lines_are_dropped(self):
        v = self.busy_voice()
        v.say("stale", 1, expires_in=0.05)
        v.say("fresh")
        time.sleep(0.1)
        FakeSpeaker.gate.set()
        self.assertTrue(v.wait(5))
        self.assertEqual(FakeSpeaker.spoken, ["first", "fresh"])

    def test_say_does_not_block_and_wait_times_out(self):
        v = self.busy_voice()
        start = time.monotonic()
        for i in range(100):
            v.say(str(i))
        self.assertLess(time.monotonic() - start, 0.5)
        self.assertFalse(v.wait(0.05))
        FakeSpeaker.gate.set()

    def test_restarts_and_repeats_line_when_process_dies(self):
        FakeSpeaker.die_on = {"boom"}
        v = self.voice()
        v.say("boom")
        v.say("next")
        self.assertTrue(v.wait(5))
        self.assertEqual(FakeSpeaker.spoken, ["boom", "next"])
        self.assertEqual(len(FakeSpeaker.made), 2)
        self.assertIsNone(v.last_error)

    def test_restarts_when_process_died_while_idle(self):
        v = self.voice()
        v.say("one")
        v.wait(5)
        FakeSpeaker.made[0].up = False
        v.say("two")
        self.assertTrue(v.wait(5))
        self.assertEqual(FakeSpeaker.spoken, ["one", "two"])

    def test_prints_when_speech_is_impossible(self):
        for name, value in (("fail_start", True), ("engine_error", "no audio device")):
            with self.subTest(name):
                FakeSpeaker.fail_start = False
                setattr(FakeSpeaker, name, value)
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    v = self.voice()
                    v.say("hello")
                    self.assertTrue(v.wait(5))
                self.assertIn("hello", out.getvalue())
                self.assertTrue(v.last_error)

    def test_close_drops_queue(self):
        v = self.busy_voice()
        v.say("never")
        threading.Timer(0.1, FakeSpeaker.gate.set).start()
        v.close()
        v.close()
        v.say("after close")
        self.assertTrue(v.wait(1))
        self.assertFalse(v._thread.is_alive())
        self.assertEqual(FakeSpeaker.spoken, [])
        self.assertEqual(len(FakeSpeaker.made), 1)

    def test_settings_are_clamped(self):
        v = self.voice(rate=99, volume=-5)
        v.say("x")
        v.wait(5)
        self.assertEqual((FakeSpeaker.made[0].rate, FakeSpeaker.made[0].volume), (10, 0))

    def test_mute_prints_and_starts_no_process(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            v = self.voice(mute=True)
            v.say("quiet\nline \x00 here")
            v.say("  ")
            self.assertTrue(v.wait(5))
        self.assertEqual(out.getvalue(), "[voice] quiet line here\n")
        self.assertEqual(FakeSpeaker.made, [])


class ProtocolTest(unittest.TestCase):
    def test_text_never_reaches_the_command_line(self):
        nasty = "'; Remove-Item x; $(calc) `\" \u00e9\u4e2d\n9 b3Bz"
        sent = []
        proc = mock.MagicMock()
        proc.stdout = iter(["READY Wg==\n", "OK 1\n"])
        proc.stdin.write.side_effect = sent.append
        with mock.patch.object(voice.subprocess, "Popen", return_value=proc) as popen, \
                mock.patch.object(voice, "_kill_on_close_job", return_value=None):
            speaker = voice._Speaker(1, 90)
            speaker.start()
            self.assertIsNone(speaker.speak(nasty))
        self.assertEqual(speaker.voice, "Z")
        self.assertRegex(sent[1], r"\A1 [A-Za-z0-9+/=]+\n\Z")
        self.assertEqual(voice._unb64(sent[1].split()[1]), nasty)
        popen.assert_called_once()  # started before the text was known
        self.assertEqual(popen.call_args.kwargs["creationflags"],
                         voice.subprocess.CREATE_NO_WINDOW)


if __name__ == "__main__":
    unittest.main()
