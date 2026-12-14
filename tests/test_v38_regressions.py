#!/usr/bin/env python3
"""Regressioni v38: batteria v37 + mouse/tastiera Muse semantici."""
import pathlib, sys, tempfile, time
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import agent
from muse_workspace import Workspace, JobManager, git_diagnosis, parse_git_status_porcelain
PAGE=(ROOT/'src'/'page.html').read_text(encoding="utf-8"); UIA=(ROOT/'src'/'muse_uia.py').read_text(encoding="utf-8")+(ROOT/'src'/'muse_uia_worker.ps1').read_text(encoding="utf-8-sig")
AGENT='\n'.join(p.read_text(encoding="utf-8") for p in [*sorted((ROOT / 'src').glob('muse_agent_*.py')),ROOT/'src'/'agent.py'])

def make_agent(tmp,**kw):
    return agent.LocalAgent(agent.Config(roots=[pathlib.Path(tmp)],runtime_dir=pathlib.Path(tmp)/'runtime',token='test-token-0123456789-abcdefghij',**kw))

def test_cloaked_ghost_and_scan_complete():
    assert 'closed-popup' in UIA and 'cloakedClosed' in UIA
    assert 'data_age_ms' in PAGE and 'invalidated_during_scan' in PAGE
    assert 'scanEpoch' in PAGE and 'suppressHoverUntilPointerMove' in PAGE
    assert 'dismissed === false' in PAGE

def test_present_stale_invalidated_not_complete():
    with tempfile.TemporaryDirectory() as tmp:
        local=make_agent(tmp); local.desktop_files=lambda:[]; local.list_windows=lambda:[]
        out=local._present_ui_tree({'supported':True,'elements':[{'role':'MenuItem','name':'Nuovo','source':'menu'}],'truncated':False,'complete':True,'scan_complete':True,'stale':True,'data_age_ms':1000,'invalidated_during_scan':True},stale=True)
        assert out['complete'] is False

def test_porta_qui_merge_static():
    for marker in ('absentComplete','window_key','mai riarmare','Number(b.movable !== false)'):
        assert marker in PAGE, marker

def test_editor_job_static():
    for marker in ('file-lossy','file-stale','editorSourcePaths','base_path:basePath','beforeunload','JOB_STORAGE_KEY','restoreJob','list_jobs','dropped_chars','keepGeneration'):
        assert marker in PAGE, marker
    assert 'NON avanzare sha' in PAGE

def test_read_many_base_dedup():
    with tempfile.TemporaryDirectory() as tmp:
        root=pathlib.Path(tmp); (root/'sub').mkdir(); (root/'sub'/'a.txt').write_text('ciao', encoding='utf-8')
        ws=Workspace([root]); out=ws.read_many(['a.txt','./a.txt'],base_path=str(root/'sub'))
        assert out['shown']==1 and out['duplicates_removed']==1
        assert out['files'][0]['path_absolute'].endswith('a.txt')

def test_job_boot_id_and_list():
    jm=JobManager(); started=jm.start([sys.executable,'-c','print(1)'],cwd=ROOT,label='x'); jid=started['job_id']
    assert jid.startswith('job-') and len(jid.split('-'))==3
    assert jm.list_jobs()['total']>=1

def test_git_diagnosis_parser():
    assert git_diagnosis('fatal: detected dubious ownership',128)['error_code']=='dubious_ownership'
    assert git_diagnosis('fatal: not a git repository',128)['is_repository'] is False
    parsed=parse_git_status_porcelain('## main...origin/main [gone]\x00UU conflict.py\x00')
    assert parsed['upstream_gone'] and parsed['clean'] is False
    assert parsed['conflicted']==1 and parsed['staged']==0 and parsed['unstaged']==0
    detached=parse_git_status_porcelain('## HEAD (no branch)\x00')
    assert detached['detached'] is True

def test_semantic_mouse_free_actions_honest_linux():
    with tempfile.TemporaryDirectory() as tmp:
        local=make_agent(tmp,enable_input=True)
        for fn,args in ((local.semantic_set_value,('Campo','Edit','','testo')),(local.semantic_focus,('Campo','Edit',''))):
            try:
                fn(*args); raise AssertionError('deve dichiarare solo Windows')
            except agent.AgentError as exc:
                assert exc.status==501 and exc.details.get('mouse_used') is False
        info=local.virtual_workspace()
        assert info['virtual_monitor'] is False and info['virtual_hid'] is False
        assert info['semantic_mouse_free'] is True
        caps=local.perform({'action':'capabilities'})['result']
        sep=caps.get('input_separation') or {}
        assert sep.get('virtual_cursor_overlay') is True
        assert sep.get('virtual_monitor_driver') is False

def test_hover_identity_no_coord_fallback_static():
    assert 'identità non trovata: stale, no coord fallback' in AGENT
    assert 'expected_bounds' in AGENT and 'stessa source/bounds' in AGENT

def test_virtual_cursor_page():
    for marker in ('museCursor','Muse virtual cursor','user mouse not moved','Write to UIA field','virtual workspace / muse input','signed driver'):
        assert marker in PAGE, marker

if __name__=='__main__':
    tests=[(k,v) for k,v in sorted(globals().items()) if k.startswith('test_') and callable(v)]
    for name,fn in tests: fn(); print('ok',name)
    print(f'v38 regressions: {len(tests)} ok')
