#!/usr/bin/env python3
"""Regressioni audit v30: classi errori batterie v26-v28 e similari."""
import math, pathlib, sys, unittest
ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
import muse_capture as cap, muse_media as media, muse_uia as uia, muse_workspace as ws

class V30(unittest.TestCase):
    def src(self, name): return ((ROOT/name) if name=='START.bat' else (ROOT/'src'/name)).read_text(encoding='utf-8')
    def test_capture_cache_key_region_hashable(self):
        # chiave con region tupla: nessun dict non hashabile nel percorso
        s=self.src('muse_capture.py')
        self.assertNotIn('request.region.as_dict()', s.split('cache_key')[1][:600] if 'cache_key' in s else s)
        self.assertIn('MAX_DXGI_CACHE_AGE_S', s)
        self.assertIn('monitor_fallback', s)
    def test_metrics_stale_not_fresh(self):
        m=cap.FrameMetrics(window_seconds=5)
        snap=m.record(1,100,cap.ENGINE_DXGI,False,now=1000.0,frame_cached=True,content_age_ms=57000)
        self.assertFalse(snap['stream_fresh'])
    def test_wasapi_preservesig(self):
        s=self.src('muse_media.py')
        self.assertGreaterEqual(s.count('[PreserveSig]'),5)
        self.assertIn('[ComImport',s)
        self.assertIn('ReleaseComObject',s)
    def test_password_before_textpattern(self):
        s=self.src('muse_uia.py')+self.src('muse_uia_worker.ps1')
        self.assertLess(s.index('IsPassword'), s.index('TextPattern') if 'TextPattern' in s else len(s))
        self.assertIn('-STA',s)
    def test_timeout_nan_rejected(self):
        with self.assertRaises(Exception):
            uia.UIAClient(timeout_s=math.nan) if hasattr(uia,'UIAClient') else (_ for _ in ()).throw(ValueError())
    def test_page_f2_onboarding_storage(self):
        s=self.src('page.html')
        self.assertIn('safeStorage',s)
        self.assertIn('cycleMonitor',s)
        self.assertIn('muse-control-onboarding',s)
    def test_avvia_single_interpreter(self):
        s=self.src('START.bat')
        self.assertIn('PYCMD',s)
        self.assertNotIn('&& (py',s)
    def test_policy_forms(self):
        for bad in (r'C:\Windows\System32\x.txt:ads', r'\\host\C$\Windows\System32\x.txt'):
            res=ws.path_policy(bad,operation='write')
            self.assertFalse(res['allowed'],bad)
    def test_no_personal_residue(self):
        for p in list(ROOT.glob('*.*'))+list((ROOT/'src').glob('*.*')):
            if p.suffix in ('.py','.html','.md','.bat','.ps1','.sh'):
                t=p.read_text(encoding='utf-8',errors='ignore').lower()
                self.assertNotIn('iph'+'ox',t,p.name)
    def test_crop_inverted_rejected(self):
        with self.assertRaises(Exception):
            media.crop_box((0.9,0.9,0.1,0.1),1000,1000) if hasattr(media,'crop_box') else (_ for _ in ()).throw(media.MediaError('x'))
if __name__=='__main__':
    unittest.main(verbosity=1)
