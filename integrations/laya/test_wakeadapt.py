"""Private audio logging and missed-wake regression tests: no microphone/network/GPU."""
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import time
import unittest
import wave
from unittest.mock import patch
from asistan import izler, ses


class AudioTrace(unittest.TestCase):
    def test_audio_metadata_permissions_and_context_are_local(self):
        pcm=b'\x00\x10'*16000
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ,LAYA_TRACE_DIR=d):
            with izler.baglam(pcm,time.monotonic()-.2):
                self.assertTrue(izler.kaydet('saat kaç','T0',[{'tool':'saat_tarih'}],{'status':'done'},0))
            row=json.loads(next(Path(d).glob('*.jsonl')).read_text())
            self.assertEqual(row['durum'],'anlaşıldı')
            self.assertGreaterEqual(row['sure'],.2)
            path=Path(d)/row['ses']
            for folder in [Path(d),path.parent,path.parent.parent]:
                self.assertEqual(stat.S_IMODE(folder.stat().st_mode),0o700)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode),0o600)
            with wave.open(str(path)) as w:
                self.assertEqual((w.getframerate(),w.getnchannels(),w.getsampwidth()),(16000,1,2))
                self.assertEqual(w.readframes(16000),pcm)
            self.assertIsNone(izler._CONTEXT.get())

    def test_statuses_summary_and_explicit_wrong_understanding(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ,LAYA_TRACE_DIR=d):
            izler.kaydet('',None,[],{},0,kimlik='empty')
            izler.kaydet('karmaşık',None,[],{'status':'unsure'},0)
            with izler.baglam(b'\0\0',goose_available=False):
                izler.kaydet('rapor','T0',[],{'status':'unsure','suggested_tier':'T2'},0)
            izler.kaydet('aç','T0',[{}],{'status':'done'},0,kimlik='wrong')
            izler.kaydet('',None,[],{'deger':'yanlis'},0,phase='feedback',kimlik='wrong')
            summary=izler.ozet()
            self.assertEqual(len(summary['anlasilmayanlar']),3)
            self.assertEqual(len(summary['yanlis_anlasilanlar']),1)
            self.assertEqual({r['neden'] for r in summary['anlasilmayanlar']},{'boş','belirsiz','Goose YOK'})

    def test_retention_age_size_and_symlinks(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as external:
            root=Path(d); folder=root/'ses'/'2000-01-01';folder.mkdir(parents=True)
            stale=folder/'old.wav';stale.write_bytes(b'old');os.utime(stale,(0,0))
            a=root/'a.jsonl';a.write_bytes(b'a'*10);os.utime(a,(time.time()-10,time.time()-10))
            b=root/'b.jsonl';b.write_bytes(b'b'*10)
            outside=Path(external)/'do-not-delete.wav';outside.write_bytes(b'keep')
            (root/'ses'/'link').symlink_to(external,target_is_directory=True)
            with patch.object(izler,'MAX_BYTES',15):izler._budama(root)
            self.assertFalse(stale.exists());self.assertFalse(a.exists());self.assertTrue(b.exists())
            self.assertTrue(outside.exists())

    def test_audio_disabled_and_symlink_audio_dir(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ,LAYA_TRACE_DIR=d,LAYA_TRACE_AUDIO='0'):
            self.assertTrue(izler.kaydet('x',None,[],{},0,pcm=b'\0\0'))
            self.assertFalse((Path(d)/'ses').exists())
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as ext, patch.dict(os.environ,LAYA_TRACE_DIR=d):
            (Path(d)/'ses').symlink_to(ext,target_is_directory=True)
            self.assertFalse(izler.kaydet('x',None,[],{},0,pcm=b'\0\0'))
            self.assertEqual(list(Path(ext).iterdir()),[])


class MissedWake(unittest.TestCase):
    def test_energy_before_whisper_and_no_wake(self):
        clips=[]; events=[]
        d=ses.Dinle(lambda:lambda _:False,incele=clips.append)
        for frame in [b'\0\0'*640]*5+[b'\x00\x20'*640]*12+[b'\0\0'*640]*16:
            d.al(frame,lambda **e:events.append(e))
        self.assertEqual(len(clips),1);self.assertEqual(events,[])
        with tempfile.TemporaryDirectory() as root,patch.dict(os.environ,LAYA_TRACE_DIR=root):
            ses.uyanis_incele(lambda _:'Hey Jarvis, aç',clips[0])
            row=izler.ozet()['kacan_uyanislar'][0]
            self.assertFalse(row['sonuc']['wake_detected'])
            self.assertTrue(row['ses'])

    def test_detected_wake_never_enters_missed_queue(self):
        clips=[]
        d=ses.Dinle(lambda:lambda _:True,incele=clips.append)
        for _ in range(20):d.al(b'\x00\x20'*640,lambda **e:None)
        self.assertEqual(clips,[])

    def test_silence_does_not_run_asr(self):
        audit=ses.UyanisGunlugu()
        for _ in range(1000):self.assertIsNone(audit.al(b'\0\0'*640,0))
        self.assertLessEqual(len(audit.frames),5)


if __name__=='__main__':unittest.main()
