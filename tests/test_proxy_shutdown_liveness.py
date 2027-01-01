"""Closing a proxy must not acquire its still-blocked stdout read lock."""
import io
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest

from labyrinth_proxy import LabyrinthProxyProcess


class RetainedPipe(io.RawIOBase):
    """A descendant retains stdout after the launcher has already exited."""
    def __init__(self):
        super().__init__()
        self.entered=threading.Event()
        self.release=threading.Event()

    def readable(self):
        return True

    def readinto(self,buffer):
        self.entered.set()
        self.release.wait(5)
        return 0


class ProxyShutdownLivenessTests(unittest.TestCase):
    def test_stop_returns_while_descendant_retains_stdout_and_reader_closes_on_eof(self):
        raw=RetainedPipe()
        stream=io.BufferedReader(raw)
        process=SimpleNamespace(stdout=stream,poll=lambda:0)
        proxy=LabyrinthProxyProcess(progress_path=Path('progress'),raw_capture_path=Path('capture'),
            addon_path=Path('addon'),confdir=Path('conf'))
        reader=threading.Thread(target=proxy._read_output,args=(process,),daemon=True)
        proxy.process,proxy._reader_thread=process,reader
        reader.start()
        self.assertTrue(raw.entered.wait(1))
        done=threading.Event()
        def stop():
            try:
                proxy.stop()
            finally:
                done.set()
        stopper=threading.Thread(target=stop,daemon=True)
        try:
            stopper.start()
            self.assertTrue(done.wait(1.5),'stop blocked on buffered stdout close after bounded join')
            self.assertTrue(reader.is_alive())
            self.assertIsNone(proxy.process)
        finally:
            raw.release.set()
            reader.join(2)
            stopper.join(2)
        self.assertFalse(reader.is_alive())
        self.assertFalse(stopper.is_alive())
        self.assertTrue(stream.closed)
        self.assertTrue(raw.closed)


if __name__=='__main__':
    unittest.main()
