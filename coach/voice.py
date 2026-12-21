"""Spoken output through Windows' built-in speech engine (System.Speech).

One hidden Windows PowerShell process stays open and speaks lines sent to it on
stdin as base64, so spoken text is always data and never part of a command.
The process answers once each line has finished playing.
"""
from __future__ import annotations

import atexit
import base64
import ctypes
import heapq
import itertools
import os
import queue
import subprocess
import threading
import time

VOICE_NAME = "Microsoft Zira Desktop"
START_TIMEOUT = 20.0

# Constant script: nothing is ever interpolated into it.
# stdin:  "<rate> <volume> <base64 voice name>" once, then "<id> <base64 text>" per line.
# stdout: "READY <base64 voice>", then "OK <id>" or "ERR <id> <base64 message>" per line.
_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$utf8 = New-Object System.Text.UTF8Encoding($false)
function ConvertFrom-B64([string]$s) { $utf8.GetString([Convert]::FromBase64String($s)) }
function ConvertTo-B64([string]$s) { [Convert]::ToBase64String($utf8.GetBytes($s)) }
try {
  Add-Type -AssemblyName System.Speech
  $synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
  $cfg = [Console]::In.ReadLine().Split(' ')
  $synth.Rate = [int]$cfg[0]
  $synth.Volume = [int]$cfg[1]
  try { $synth.SelectVoice((ConvertFrom-B64 $cfg[2])) } catch { }
  [Console]::Out.WriteLine('READY ' + (ConvertTo-B64 $synth.Voice.Name))
} catch {
  [Console]::Out.WriteLine('ERR 0 ' + (ConvertTo-B64 $_.Exception.Message))
  exit 1
}
while ($null -ne ($line = [Console]::In.ReadLine())) {
  $id, $data = $line.Split(' ')
  try {
    $synth.SetOutputToDefaultAudioDevice()
    $synth.Speak((ConvertFrom-B64 $data))
    [Console]::Out.WriteLine("OK $id")
  } catch {
    [Console]::Out.WriteLine("ERR $id " + (ConvertTo-B64 $_.Exception.Message))
  }
}
$synth.Dispose()
"""


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8", "replace")).decode("ascii")


def _unb64(data: str) -> str:
    try:
        return base64.b64decode(data).decode("utf-8", "replace")
    except ValueError:
        return "unknown error"


def _clean(text) -> str:
    """One line, no control characters."""
    return " ".join("".join(c if c.isprintable() else " " for c in str(text)).split())


def _print(text: str) -> None:
    line = f"[voice] {text}"
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        print(line.encode("ascii", "replace").decode("ascii"), flush=True)
    except (OSError, ValueError):
        pass  # no usable console


def _kill_on_close_job(proc: subprocess.Popen):
    """Tie proc to a job object that Windows kills when our process ends, however it ends.

    Returns the job handle, or None (then stdin closing still ends the process).
    """
    try:
        from ctypes import wintypes

        class Basic(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64),
                        ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", wintypes.DWORD),
                        ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t),
                        ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t),
                        ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class Extended(ctypes.Structure):
            _fields_ = [("Basic", Basic), ("IoInfo", ctypes.c_uint64 * 6),
                        ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = Extended()
        info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if (k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
                and k32.AssignProcessToJobObject(job, int(proc._handle))):
            return job
        k32.CloseHandle(job)
    except (AttributeError, OSError, ValueError):
        pass
    return None


class _Speaker:
    """The PowerShell process. speak() is used by one thread; kill() by any."""

    def __init__(self, rate: int, volume: int):
        exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                           "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
        encoded = base64.b64encode(_SCRIPT.encode("utf-16-le")).decode("ascii")
        self._proc = subprocess.Popen(
            [exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="ascii", errors="replace", bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self._job = _kill_on_close_job(self._proc)
        self._replies: queue.Queue = queue.Queue()
        self._ids = itertools.count(1)
        self.voice = ""
        threading.Thread(target=self._read, name="voice-reader", daemon=True).start()
        try:
            self._send(f"{rate} {volume} {_b64(VOICE_NAME)}")
        except OSError:
            pass  # start() reports it

    @property
    def pid(self) -> int:
        return self._proc.pid

    def _read(self) -> None:
        try:
            for line in self._proc.stdout:
                self._replies.put(line.split())
        except (OSError, ValueError):
            pass
        self._replies.put(None)

    def _send(self, line: str) -> None:
        try:
            self._proc.stdin.write(line + "\n")
            self._proc.stdin.flush()
        except ValueError as e:  # pipe already closed
            raise OSError(str(e)) from e

    def _reply(self, timeout: float) -> list[str]:
        try:
            parts = self._replies.get(timeout=timeout)
        except queue.Empty:
            raise OSError("speech process did not answer in time") from None
        if not parts:
            raise OSError("speech process ended")
        return parts

    def start(self) -> None:
        """Wait until the process can speak. Raises OSError if it cannot."""
        parts = self._reply(START_TIMEOUT)
        if parts[0] != "READY":
            raise OSError(_unb64(parts[-1]))
        self.voice = _unb64(parts[-1])

    def alive(self) -> bool:
        return self._proc.poll() is None

    def speak(self, text: str) -> str | None:
        """Speak and block until done. Returns an engine error message, or None.

        Raises OSError if the process itself died or hung.
        """
        ident = str(next(self._ids))
        self._send(f"{ident} {_b64(text)}")
        parts = self._reply(20.0 + 0.3 * len(text))
        if parts[:2] == ["OK", ident]:
            return None
        if parts[0] == "ERR":
            return _unb64(parts[-1])
        raise OSError("unexpected answer from the speech process")

    def kill(self) -> None:
        try:
            self._proc.kill()
            self._proc.wait(5)
        except (OSError, subprocess.TimeoutExpired):
            pass
        try:
            self._proc.stdin.close()
        except (OSError, ValueError):
            pass
        job, self._job = self._job, None
        if job:
            ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(job))


class Voice:
    """Priority speech queue. say() never blocks; urgent (1) lines go first.

    A line being spoken is never cut off by a more urgent one. close() stops
    at once and drops what is queued, so call wait() first to let it finish.
    last_error holds the latest speech problem, or None.
    """

    def __init__(self, rate: int = 1, volume: int = 90, mute: bool = False):
        self._rate = max(-10, min(10, int(rate)))
        self._volume = max(0, min(100, int(volume)))
        self._mute = bool(mute)
        self._cond = threading.Condition()
        self._heap: list = []
        self._seq = itertools.count()
        self._busy = False
        self._closed = False
        self._speaker: _Speaker | None = None
        self.last_error: str | None = None
        self._thread = threading.Thread(target=self._run, name="voice", daemon=True)
        self._thread.start()
        atexit.register(self.close)

    def __enter__(self) -> "Voice":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def say(self, text: str, priority: int = 2, expires_in: float = 15.0) -> None:
        """Queue a line. It is dropped if it has not started within expires_in seconds."""
        text = _clean(text)
        if not text:
            return
        with self._cond:
            if self._closed:
                return
            heapq.heappush(self._heap, (priority, next(self._seq),
                                        time.monotonic() + expires_in, text))
            self._cond.notify_all()

    def wait(self, timeout: float | None = None) -> bool:
        """Block until everything queued was spoken or dropped. False on timeout."""
        with self._cond:
            return self._cond.wait_for(
                lambda: self._closed or (not self._heap and not self._busy), timeout)

    def close(self) -> None:
        with self._cond:
            if self._closed:
                return
            self._closed = True
            self._heap.clear()
            speaker = self._speaker
            self._cond.notify_all()
        if speaker:
            speaker.kill()
        if threading.current_thread() is not self._thread:
            self._thread.join(10)
        atexit.unregister(self.close)

    # worker thread

    def _run(self) -> None:
        if not self._mute:
            self._ready_speaker()  # start early so the first line is not late
        while True:
            with self._cond:
                self._busy = False
                self._cond.notify_all()
                self._cond.wait_for(lambda: self._closed or self._heap)
                if self._closed:
                    return
                _, _, deadline, text = heapq.heappop(self._heap)
                self._busy = True
            try:
                self._deliver(text, deadline)
            except Exception as e:  # one bad line must not silence the coach
                self.last_error = f"{type(e).__name__}: {e}"

    def _deliver(self, text: str, deadline: float) -> None:
        for _ in range(2):  # a second try if the process dies mid-line
            if self._closed:
                return
            speaker = None if self._mute else self._ready_speaker()
            if self._closed or time.monotonic() > deadline:
                return
            if speaker is None:
                break
            try:
                error = speaker.speak(text)
            except OSError as e:
                self._drop_speaker(str(e))
                continue
            if error is None:
                self.last_error = None
                return
            self.last_error = error
            break
        if not self._closed:
            _print(text)  # muted, or speech is unavailable

    def _ready_speaker(self) -> _Speaker | None:
        """The running speech process, (re)started if needed; None if impossible."""
        if self._speaker and self._speaker.alive():
            return self._speaker
        if self._speaker:
            self._drop_speaker("speech process ended")
        try:
            speaker = _Speaker(self._rate, self._volume)
        except OSError as e:
            self.last_error = str(e)
            return None
        with self._cond:
            self._speaker = speaker  # published first, so close() can kill it
            closed = self._closed
        if closed:
            speaker.kill()
            return None
        try:
            speaker.start()
        except OSError as e:
            self._drop_speaker(str(e))
            return None
        return speaker

    def _drop_speaker(self, reason: str) -> None:
        with self._cond:
            speaker, self._speaker = self._speaker, None
        if speaker:
            speaker.kill()
        if not self._closed:
            self.last_error = reason
