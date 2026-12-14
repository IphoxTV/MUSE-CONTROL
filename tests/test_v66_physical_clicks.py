#!/usr/bin/env python3
"""Atomic physical right/double clicks, SendInput timing, consent."""
from __future__ import annotations
import pathlib, sys, tempfile, unittest
from unittest.mock import patch
ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
import agent, muse_contract as contract
from muse_agent_common import APP_VERSION
PAGE=(ROOT/'src/page.html').read_text(encoding='utf-8')
TARGET={"native_handle":4242,"process_name":"obs64.exe","title":"OBS Studio","window_key":"hwnd:4242","pid":99}
def make(tmp):
 return agent.LocalAgent(agent.Config(roots=[pathlib.Path(tmp)],runtime_dir=pathlib.Path(tmp)/'runtime',token='x'*32,enable_input=True,enable_write=True,enable_scripts=True,enable_clipboard=True))
def approve(a):
 out=a.perform({"action":"request_physical_input","reason":"OBS","target_identity":TARGET})['result']
 a.perform({"action":"decide_physical_input","approved":True,"request_id":out['physical_consent']['request_id']})
 a._foreground_probe_identity=lambda:dict(TARGET)
class V66Tests(unittest.TestCase):
 def test_sendinput_right_double_timing_flags(self):
  with tempfile.TemporaryDirectory() as tmp:
   a=make(tmp); batches=[]; sleeps=[]
   a._send_input_windows=lambda events,action='',point=None:batches.append((action,events,point)) or {}
   with patch('muse_agent_input.time.sleep',lambda s:sleeps.append(s)):
    a._click_windows(2700,900,'right',False,dwell=.03)
    self.assertEqual([b[0] for b in batches],['click-right-move','click-right-down-1','click-right-up-1'])
    self.assertEqual(batches[1][1][0][1],0x0008);self.assertEqual(batches[2][1][0][1],0x0010)
    batches.clear();sleeps.clear()
    a._click_windows(100,100,'left',True,dwell=.03)
    self.assertEqual([b[0] for b in batches],['click-left-move','click-left-down-1','click-left-up-1','click-left-down-2','click-left-up-2'])
    self.assertEqual(sleeps,[.03,.035,.09,.035])
    self.assertFalse(any(e[1]==0x0001 for _,ev,_ in batches[1:] for e in ev))
 def test_context_menu_no_dismiss_esc(self):
  with tempfile.TemporaryDirectory() as tmp:
   a=make(tmp);calls=[]
   a.dismiss_shell=lambda **k:calls.append('dismiss') or {}
   a.click=lambda x,y,button,monitor=None:calls.append((button,x,y)) or {'mouse_restored':True}
   with patch('muse_agent_shell.platform.system',lambda:'Linux'):
    out=a.context_menu(10,20,allow_physical=True)
   self.assertEqual(calls,[('right',10,20)]);self.assertIsNone(out['dismiss'])
 def test_consent_approved_all_gestures_denied_none(self):
  with tempfile.TemporaryDirectory() as tmp:
   a=make(tmp);calls=[]
   a.click=lambda x,y,button='left',double=False,monitor=None:calls.append(('click',button,double)) or {'mouse_used':True,'mouse_restored':True,'input_mode':'physical-sendinput'}
   a.mouse_button=lambda button,down,x,y,monitor=None:calls.append(('button',button,down)) or {'mouse_used':True,'mouse_restored':True,'input_mode':'physical-sendinput'}
   a.mouse_move=lambda x,y,monitor=None:calls.append(('move',x,y)) or {'mouse_used':True,'mouse_restored':False,'input_mode':'physical-sendinput'}
   a.scroll=lambda dx,dy,x,y,monitor=None:calls.append(('scroll',dx,dy)) or {'mouse_used':True,'mouse_restored':True,'input_mode':'physical-sendinput'}
   a.capture_screenshot=lambda monitor=None:{'width':10,'height':10}
   for payload in ({'action':'click','x':1,'y':2,'button':'right','physical_armed':True},{'action':'double_click','x':1,'y':2,'physical_armed':True}):
    with self.assertRaises(agent.AgentError):a.perform(payload)
   self.assertEqual(calls,[])
   approve(a)
   for payload in (
    {'action':'click','x':1,'y':2,'button':'left','physical_armed':True},
    {'action':'click','x':1,'y':2,'button':'right','physical_armed':True},
    {'action':'double_click','x':1,'y':2,'button':'left','physical_armed':True},
    {'action':'mouse_down','x':1,'y':2,'button':'left','physical_armed':True},
    {'action':'mouse_move','x':30,'y':2,'physical_armed':True},
    {'action':'mouse_up','x':30,'y':2,'button':'left','physical_armed':True},
    {'action':'scroll','x':1,'y':2,'delta_y':120,'physical_armed':True}):
    self.assertTrue(a.perform(payload)['ok'],payload)
   self.assertIn(('click','right',False),calls);self.assertIn(('click','left',True),calls)
   self.assertIn(('button','left',True),calls);self.assertIn(('scroll',0,120),calls)
 def test_page_gesture_recognizer_version(self):
  self.assertEqual(APP_VERSION,'v72');self.assertEqual(contract.CONTRACT_VERSION,'v72.1')
  for needle in ('pendingPhysicalClick','pending.monitor === clickMonitor',"action:'double_click', button:'left'","send({action:'click', button, x:clickPoint.x","dragStarted","Math.hypot(point.x-activePointer.start.x"):
   self.assertIn(needle,PAGE)
  physical=PAGE[PAGE.index('let pendingPhysicalClick'):PAGE.index("stage.addEventListener('pointermove'")]
  self.assertNotIn("action:'context_menu'",physical)
  self.assertNotIn("action:'mouse_down'",physical)
if __name__=='__main__':unittest.main()
