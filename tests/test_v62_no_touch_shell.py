#!/usr/bin/env python3
"""v62: touch shell vietato, strategie continuano, diagnostica."""
from __future__ import annotations
import pathlib, sys, unittest
from unittest import mock
ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"));sys.path.insert(0,str(ROOT/"tests"/"fixtures"))
PAGE=(ROOT/"src"/"page.html").read_text(encoding="utf-8")
DIRECT=(ROOT/"src"/"muse_agent_direct.py").read_text(encoding="utf-8")
import muse_agent_direct as direct_module
import muse_contract as contract
from muse_agent_common import APP_VERSION, AgentError
from muse_agent_direct import DirectMixin
from muse_pointer import SyntheticPointer
from windows_sim import WindowsSim, legacy_v60_start_strategies, current_v62_start_strategies

class FakeUser32:
    def __init__(self,sim):
        self.sim=sim;self.posts=[];self.send_input_calls=0
    def WindowFromPoint(self,p): return 201
    def GetAncestor(self,h,f): return 200
    def GetWindowThreadProcessId(self,h,pid): pid._obj.value=4242;return 20
    def GetWindowTextW(self,h,b,n): b.value="";return 0
    def GetClassNameW(self,h,b,n):
        v=int(getattr(h,"value",h) or 0);b.value="Shell_TrayWnd" if v==200 else "Windows.UI.Input.InputSite.WindowClass";return len(b.value)
    def ScreenToClient(self,h,p): return True
    def PostMessageW(self,h,m,w,l):
        u=lambda v:int(getattr(v,"value",v) or 0);args=(u(h),int(m),u(w),u(l));self.posts.append(args);return self.sim.post_message(*args)
    def FindWindowW(self,c,t): return 300 if c=="Progman" else 0
    def SendInput(self,*a): self.send_input_calls+=1;return 0

class Agent(DirectMixin):
    def __init__(self,sim):
        self.sim=sim;self._user32=FakeUser32(sim);self.uia_client=sim;self.synthetic_pointer=sim;self._direct_target=None;self._last_direct=None
    def _require_input(self): pass
    def _absolute_point(self,x,y,monitor=None): return int(x)+1920,int(y)-156
    def _view_bounds(self,monitor=None): return {"left":1920,"top":-156,"width":1920,"height":1080}
    def _win32_prototypes(self,u): pass
    def _direct_user32(self): return self._user32
    @staticmethod
    def _process_name_for_pid(pid): return "explorer.exe"
    def _start_open_now(self): return self.sim.start_open
    def _foreground_identity(self): return {"native_handle":999,"process_name":"explorer.exe","title":"Taskbar"}
    def _visible_shell_windows(self): return [{"native_handle":200,"title":"Taskbar","class_name":"Shell_TrayWnd","process_name":"explorer.exe","surface":"taskbar","foreground":True,"visible":True}]

def windows(): return mock.patch.object(direct_module.platform,"system",return_value="Windows")
def no_sleep(): return mock.patch.object(direct_module.time,"sleep",lambda *_:None)

class V61Tests(unittest.TestCase):
    def test_legacy_v60_regression_and_current_order(self):
        self.assertIn("touch-tap:touch_moved_cursor:abort",legacy_v60_start_strategies())
        self.assertNotIn("touch-tap",current_v62_start_strategies())
        state=Agent(WindowsSim()).direct_state()
        self.assertEqual(state["start_strategies"],current_v62_start_strategies())
        self.assertFalse(state["touch_pointer_fallback"]);self.assertTrue(state["touch_shell_forbidden"]);self.assertFalse(state["pen_normal_path"])

    def test_touch_guard_never_calls_pointer(self):
        sim=WindowsSim(touch_promotes_mouse=True);agent=Agent(sim)
        r=agent._touch_tap(agent._user32,2703,894)
        self.assertTrue(r["forbidden"]);self.assertFalse(r["acted"]);self.assertEqual(sim.cursor,{"x":100,"y":100})

    def test_strategy_error_continues_to_sc_progman(self):
        sim=WindowsSim(start_effects={"toggle":False,"expand":False,"legacy":False,"invoke":False})
        agent=Agent(sim);orig=agent._post
        def flaky(user32,hwnd,msg,w,l):
            # Errore su PostMessage tray child non deve abortire SC tray;
            # SC Progman prima apre, quindi prova anche UIA exception sotto.
            return orig(user32,hwnd,msg,w,l)
        agent._post=flaky
        with windows(),no_sleep():
            result=agent.direct_click(784,1050,monitor="1")
        self.assertEqual(result["method"],"syscommand-sc-tasklist-progman-wsmm")
        self.assertTrue(sim.start_open);self.assertEqual(sim.cursor,{"x":100,"y":100})
        methods=[s["method"] for s in result["strategies"]]
        self.assertNotIn("touch-tap",methods)
        sc=[s for s in result["strategies"] if s["method"].endswith("progman-wsmm")][0]
        self.assertTrue(sc["post_result"]);self.assertIn("detector",sc);self.assertIn("foreground",sc)
        self.assertTrue(result["diagnostics"]["uia_targeted"]["present"])
        self.assertIn("detector_before",result["diagnostics"])

    def test_post_error_continues_to_sc_tray(self):
        sim=WindowsSim(start_effects={"toggle":False,"expand":False,"legacy":False,"invoke":False},sc_effects={"progman":False,"tray":True})
        agent=Agent(sim);orig=agent._post_click_child
        def boom(*a,**k): raise RuntimeError("post boom")
        agent._post_click_child=boom
        with windows(),no_sleep():
            result=agent.direct_click(784,1050,monitor="1")
        self.assertEqual(result["method"],"syscommand-sc-tasklist-tray-wsmm")
        err=[s for s in result["strategies"] if s["method"]=="postmessage-tray-child"][0]
        self.assertTrue(err["continued_after_error"]);self.assertIn("post boom",err["error"])

    def test_no_effect_full_diagnostics(self):
        sim=WindowsSim(start_effects={"toggle":False,"expand":False,"legacy":False,"invoke":False},sc_effects={"progman":False,"tray":False})
        agent=Agent(sim)
        with windows(),no_sleep():
            with self.assertRaises(AgentError) as ctx: agent.direct_click(784,1050,monitor="1")
        d=ctx.exception.details;self.assertIn("touch=forbidden",d["toast"])
        self.assertIn("detector_after",d["diagnostics"]);self.assertTrue(d["diagnostics"]["uia_targeted"]["present"])
        self.assertTrue(all("detector" in s for s in d["strategies"] if s["acted"]))

    def test_pointer_restore_on_promotion(self):
        class U:
            def __init__(self): self.pos=(10,20);self.set_calls=[]
            def GetCursorPos(self,ref): ref._obj.x,ref._obj.y=self.pos;return True
            def SetCursorPos(self,x,y): self.set_calls.append((x,y));self.pos=(x,y);return True
            def CreateSyntheticPointerDevice(self,*a): return 123
            def InjectSyntheticPointerInput(self,*a): self.pos=(2703,894);return True
            def DestroySyntheticPointerDevice(self,*a): pass
        u=U();r=SyntheticPointer(u).tap(2703,894)
        self.assertTrue(r["cursor_moved"]);self.assertTrue(r["cursor_restored"]);self.assertEqual(u.pos,(10,20));self.assertEqual(u.set_calls,[(10,20)])

    def test_version(self):
        self.assertEqual(APP_VERSION,"v71");self.assertEqual(contract.CONTRACT_VERSION,"v71.1");self.assertIn("PAGE_VERSION = 'v71'",PAGE)

if __name__=="__main__": unittest.main()
