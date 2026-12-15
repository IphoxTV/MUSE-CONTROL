"""v81: real v80 audit/zoom/selector/OCR false blocks."""
import io, sys, tempfile, unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'));sys.path.insert(0,str(ROOT/'tests'))
from test_v78_lens_zoom import fake_agent
import muse_agent_audit as audit
PAGE=(ROOT/'src/page.html').read_text(encoding='utf-8')

def jpeg(color, patch=None):
    from PIL import Image, ImageDraw
    im=Image.new('RGB',(3840,1080),color)
    if patch: ImageDraw.Draw(im).rectangle(patch,fill=(255,255,255))
    b=io.BytesIO();im.save(b,format='JPEG',quality=92);return b.getvalue()

class Ctx:
    def elements(self): return [
      {'name':'Start','role':'Button','automation_id':'StartButton','source':'shell','x':10,'y':1040,'width':48,'height':40,'owner_monitor':1},
      {'name':'Start','role':'Button','automation_id':'StartButton','source':'shell','x':1930,'y':1040,'width':48,'height':40,'owner_monitor':2}]
    def selected_monitor(self): return 'all'
    def has(self,name): return name=='monitor_bounds'
    def call(self,name,*a): return {'left':0,'top':0,'width':3840,'height':1080}
    def is_windows(self): return True
    def monitors(self): return [{'number':1,'left':0,'top':0,'width':1920,'height':1080},{'number':2,'left':1920,'top':0,'width':1920,'height':1080}]

class V81(unittest.TestCase):
    def test_audit_start_all_resolves_per_monitor(self):
        runner=audit.AuditRunner.__new__(audit.AuditRunner)
        out=runner._check_start_resolve(Ctx())
        self.assertEqual(out['status'],'pass',out)
        self.assertEqual(set(out['details']['resolved_by_monitor']),{'1','2'})
    def test_small_cursor_clock_change_tolerant_stable(self):
        with tempfile.TemporaryDirectory() as tmp:
            local=fake_agent(tmp); frames=[jpeg((10,10,10)),jpeg((10,10,10),(3800,1040,3830,1070))];i=[0]
            def cap(monitor=None,force_fresh=False):
                data=frames[i[0]%2];i[0]+=1;return data,{'left':-1920,'top':0,'width':3840,'height':1080,'view_bounds':{'left':-1920,'top':0,'width':3840,'height':1080}}
            local.capture_frame=cap
            snap=local.read_snapshot({'expected_text':'Salva','stable_timeout_ms':0})
            self.assertTrue(snap['frame']['stable'],snap['frame'])
            self.assertTrue(snap['frame']['tolerant_stable'])
            self.assertTrue(snap['verified'])
    def test_zoom_enters_animated_frame_semantic_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            local=fake_agent(tmp);frames=[jpeg((0,0,0)),jpeg((255,255,255))];i=[0]
            def cap(monitor=None,force_fresh=False):
                data=frames[i[0]%2];i[0]+=1;return data,{'left':-1920,'top':0,'width':3840,'height':1080,'view_bounds':{'left':-1920,'top':0,'width':3840,'height':1080}}
            local.capture_frame=cap
            out=local.command({'text':'zoom Salva'})
            self.assertTrue(out['ok'],out)
            snap=out['result']['read_before_act']
            self.assertFalse(snap['frame']['stable'])
            self.assertTrue(snap['animated_frame_tolerated'])
            self.assertTrue(snap['verified'])
    def test_ocr_unavailable_declared_not_unreadable(self):
        with tempfile.TemporaryDirectory() as tmp:
            local=fake_agent(tmp);local._ocr_capability_cache={'available':False,'engine':None,'path':None,'reason':'no OCR'}
            snap=local.read_snapshot({'expected_text':'Salva'})
            self.assertTrue(snap['readable']);self.assertTrue(snap['ocr_unavailable_declared'])
            self.assertFalse(any('OCR' in r for r in snap['unreadable_reasons']))
            self.assertTrue(any('OCR unavailable' in n for n in snap['notes']))
    def test_command_box_atomic_set_and_paste(self):
        for needle in ('setFieldValueAtomic','insertFieldBlockAtomic',
                       'museControlSetCommand','insertReplacementText',
                       'insertFromPaste','valueVerified','simulated_typing:false'):
            self.assertIn(needle,PAGE)
        self.assertNotIn("$('cmdInput').value = tpl.text",PAGE)
        self.assertNotIn("$('cmdInput').value = item.text",PAGE)
    def test_selector_not_truncated(self):
        self.assertIn('width:min(276px',PAGE)
        self.assertIn('min-width:168px; max-width:none; width:100%',PAGE)
        self.assertIn('All together (mosaic)',PAGE)
if __name__=='__main__':unittest.main()
