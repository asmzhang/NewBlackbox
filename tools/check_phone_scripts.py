"""Actual phone JS editor/import/load/log/unload and official Frida handover."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shlex
import subprocess
import time
import traceback
import xml.etree.ElementTree as ET

from checklib import dump_ui, hide_keyboard, raw_text_input, scroll_to, set_field, type_text

HOST='top.niunaijun.blackbox';PACKAGE='dev.nativeengine.fixture'
DIRECTORY='/data/user/0/'+HOST+'/blackbox/data/user/0/'+PACKAGE+'/files/'

def verify(serial,output):
    import frida
    checks,evidence={},{}
    adapter=session=device=None;port=None
    result={'passed':False,'checks':checks,'evidence':evidence,'serial':serial}
    filename='p16-fixture-direct.js'
    def adb(*args):return subprocess.run(['adb','-s',serial,*args],capture_output=True,check=True).stdout
    def ui():
        return dump_ui(adb,'/data/local/tmp/phone-js-ui.xml')
    def find(text=None,desc=None,resource=None,contains=None,timeout=10):
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            for node in ui().iter('node'):
                if text is not None and node.get('text')!=text:continue
                if desc is not None and node.get('content-desc')!=desc:continue
                if resource is not None and node.get('resource-id')!=resource:continue
                if contains is not None and contains not in node.get('text',''):continue
                if node.get('enabled')=='false':continue
                return node
        raise AssertionError('UI missing: '+str((text,desc,resource,contains)))
    def tap(**query):
        try:node=find(**query)
        except AssertionError:  # a raised IME clips the page on API 29
            hide_keyboard(adb)
            node=scroll_to(adb,find,**query)
        left,top,right,bottom=map(int,re.findall(r'\d+',node.get('bounds','')))
        adb('shell','input','tap',str((left+right)//2),str((top+bottom)//2))
    def tap_resource_suffix(suffix,timeout=10):
        # The system file picker differs per build: GMS uses
        # com.google.android.documentsui, AOSP uses com.android.documentsui.
        # Match the widget by id suffix instead of a hard-coded package.
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            for node in ui().iter('node'):
                if node.get('resource-id','').endswith(suffix) and node.get('enabled')!='false':
                    left,top,right,bottom=map(int,re.findall(r'\d+',node.get('bounds','')))
                    adb('shell','input','tap',str((left+right)//2),str((top+bottom)//2));return node
            time.sleep(.5)
        raise AssertionError('UI missing resource suffix: '+suffix)
    def enter(desc,text):
        # API 29 has no `input keycombination` and the IME rewrites ASCII
        # punctuation, so delete exactly as many characters as the field holds
        # (MOVE_END + N*DEL, inside the IME guard) and type with every IME
        # disabled; the editor appends its auto-indent, hence rstrip().
        check('edited_'+desc,set_field(adb,tap,find,text,desc=desc)==text.rstrip())
    def check(name,value):
        checks[name]=bool(value)
        if not value:raise AssertionError(name)
    def until(action,predicate,timeout=12):
        end=time.monotonic()+timeout;last=None
        while time.monotonic()<end:
            try:last=action()
            except (subprocess.CalledProcessError,ValueError):time.sleep(.1);continue
            if predicate(last):return last
            time.sleep(.1)
        raise AssertionError('wait timed out: '+str(last)[:600])
    def read():return json.loads(adb('exec-out','run-as',HOST,'cat',DIRECTORY+'nativeengine-resident-state.json'))
    def open_phone():
        # A stray system file picker (documentsui) can cover the host UI after
        # an interrupted import; dismiss it before driving the host activity.
        adb('shell','am','force-stop','com.android.documentsui')
        adb('shell','am','force-stop','com.google.android.documentsui')
        adb('shell','am','start','-W','-n',HOST+'/top.niunaijun.blackboxa.view.main.MainActivity')
        if not any(n.get('content-desc')=='选择目标应用' for n in ui().iter('node')):tap(desc='更多选项');tap(text='分析会话')
        if PACKAGE not in find(desc='选择目标应用').get('text',''):tap(desc='选择目标应用');tap(contains=PACKAGE)
        workspace=find(desc='选择工作区')
        if not any(n.get('text')=='JS 脚本' for n in workspace.iter('node')):tap(desc='选择工作区');tap(text='JS 脚本')
    def screenshot(name):
        path=output.with_name(output.stem+'-'+name+'.png');path.write_bytes(adb('exec-out','screencap','-p'));return str(path)
    previous=subprocess.run(['adb','-s',serial,'shell','run-as',HOST,'cat',DIRECTORY+'nativeengine-resident.json'],capture_output=True)
    backup=previous.stdout if previous.returncode==0 else None
    try:
        adb('shell','run-as',HOST,'rm','-f',DIRECTORY+'nativeengine-resident.json');adb('shell','am','force-stop',HOST)
        open_phone();check('js_editor_in_same_host',find(desc='analysis_script_source') is not None)
        tap(desc='启用并启动目标');find(text='纸页')
        runtime=json.loads(adb('exec-out','run-as',HOST,'cat',DIRECTORY+'nativeengine-runtime-probe.json'))['events'][-1];pid=runtime['pid'];result['pid']=pid
        until(read,lambda x:x.get('pid')==pid and x['status']=='active');open_phone();tap(desc='刷新分析会话')
        enter('analysis_script_name','edited.js');enter('analysis_script_source',"send({event:'edited',value:42});")
        tap(desc='加载 JS 脚本');find(contains='已加载：edited.js')
        state=until(read,lambda x:any(t['kind']=='script' and t['state']=='running' for t in x['tasks']))
        check('phone_loads_edited_raw_js',state['tasks'][-1]['started_by']=='phone' and state['tasks'][-1]['config']['source_sha256']==hashlib.sha256(b"send({event:'edited',value:42});").hexdigest())
        tap(desc='查看脚本日志');find(contains='edited');check('phone_reads_send_log','42' in find(desc='分析会话详情').get('text',''))
        tap(desc='卸载 JS 脚本');find(contains='卸载完成')
        check('phone_unloads_edited_script',until(read,lambda x:x['tasks'][-1]['script_id']==0)['tasks'][-1]['state']=='stopped')
        enter('analysis_script_source','function {');tap(desc='加载 JS 脚本');find(contains='SCRIPT_COMPILE')
        check('phone_displays_compilation_error',True)
        source=(Path(__file__).parent/'examples/fixture-direct.js').read_bytes()
        local=output.with_name(filename);local.write_bytes(source);adb('push',str(local),'/sdcard/Download/'+filename)
        adb('shell','am','broadcast','-a','android.intent.action.MEDIA_SCANNER_SCAN_FILE','-d','file:///sdcard/Download/'+filename)
        tap(desc='导入 JS 文件')
        # The picker's search box is an EditText too: without the IME guard the
        # query becomes "p6－fixture－direct" ('-' -> '－', digits dropped) and the
        # list reports no matches.
        with raw_text_input(adb):
            tap_resource_suffix(':id/option_menu_search')
            adb('shell','input','keyevent','KEYCODE_MOVE_HOME')
            adb('shell','input','keyevent',*['KEYCODE_FORWARD_DEL']*200)
            adb('shell','input','text','p16-fixture-direct')
        adb('shell','input','keyevent','KEYCODE_ENTER')
        tap(text=filename)
        # The picker hands control back to a re-created activity, and the details
        # pane that echoes "已导入：…" is not part of the visible accessibility
        # tree on every API 29 re-render, so assert the real effect instead: the
        # editor now holds the imported file name.
        end=time.monotonic()+10
        while time.monotonic()<end:
            try:
                if find(desc='analysis_script_name',timeout=1).get('text')==filename:break
            except AssertionError:pass
        else:raise AssertionError('UI missing: imported file name')
        check('imported_exact_utf8_source',find(desc='analysis_script_source').get('text','')==source.decode())
        check('imported_file_name',find(desc='analysis_script_name').get('text')==filename)
        tap(desc='加载 JS 脚本');find(contains='已加载：'+filename)
        state=until(read,lambda x:x['tasks'][-1]['state']=='running' and x['tasks'][-1]['received']>=4);task=state['tasks'][-1];task_id=task['task_id']
        check('imported_source_hash_matches',task['config']['source_sha256']==hashlib.sha256(source).hexdigest())
        tap(desc='查看脚本日志');find(contains='direct-result')
        text=find(desc='分析会话详情').get('text','');check('phone_direct_java_native_results','"java":42' in text and '"native":42' in text)
        evidence['phone_logs']=screenshot('logs')
        tap(desc='打开分析目标');find(text='纸页')
        endpoint=state['endpoint'];port=int(adb('forward','tcp:0','tcp:'+str(endpoint['port'])).strip());device=frida.get_device_manager().add_remote_device('127.0.0.1:'+str(port),token=endpoint['token'])
        session=device.attach(pid);adapter=session.create_script((Path(__file__).parent/'scripts/resident-client.js').read_text(encoding='utf-8'),runtime='qjs');adapter.load();api=adapter.exports_sync
        logs=api.request('task.logs',{'task_id':task_id,'limit':16});check('standard_pc_reads_same_phone_script_without_takeover',logs['events'] and api.status()['controller']=='phone')
        api.takeover();open_phone();tap(desc='刷新分析会话');find(contains='运行中 · PC 控制')
        tap(desc='加载 JS 脚本');find(contains='CONTROL_REQUIRED');check('phone_load_respects_pc_control',True)
        tap(desc='打开分析目标');find(text='纸页');adapter.unload();session.detach();adapter=session=None
        after=until(read,lambda x:x['controller']=='phone',timeout=10);row=next(t for t in after['tasks'] if t['task_id']==task_id)
        check('original_user_script_survives_pc_disconnect',row['script_id']==task['script_id'] and row['state']=='running')
        count=row['received'];until(read,lambda x:next(t for t in x['tasks'] if t['task_id']==task_id)['received']>count)
        check('raw_hooks_continue_after_pc_disconnect',True)
        open_phone();tap(desc='刷新分析会话');tap(desc='卸载 JS 脚本');find(contains='卸载完成')
        final=until(read,lambda x:next(t for t in x['tasks'] if t['task_id']==task_id)['script_id']==0)
        check('phone_unloads_original_script_after_handover',next(t for t in final['tasks'] if t['task_id']==task_id)['state']=='stopped')
        tap(desc='查看脚本日志');check('logs_remain_after_unload','JS 日志' in find(desc='分析会话详情').get('text',''))
        evidence['stopped']=screenshot('stopped')
        tap(desc='打开分析目标');find(text='纸页');sample=json.loads(adb('exec-out','run-as',HOST,'cat',DIRECTORY+'instrumentation-sample.json'))
        check('normal_target_results_preserved',(sample['java'],sample['native'],sample['trace_result'])==(42,42,45))
        open_phone();check('draft_preserved_across_activity_reopen',find(desc='analysis_script_source').get('text','')==source.decode())
        evidence['final']={k:v for k,v in final.items() if k!='endpoint'};result['passed']=all(checks.values())
    except Exception as error:result.update(error=str(error),traceback=traceback.format_exc())
    finally:
        if adapter is not None:
            try:adapter.exports_sync.relinquish();adapter.unload()
            except Exception:pass
        if session is not None:
            try:session.detach()
            except Exception:pass
        if port is not None:adb('forward','--remove','tcp:'+str(port))
        if backup is None:adb('shell','run-as',HOST,'rm','-f',DIRECTORY+'nativeengine-resident.json')
        else:subprocess.run(['adb','-s',serial,'shell','run-as',HOST,'sh','-c','"cat > '+DIRECTORY+'nativeengine-resident.json"'],input=backup,capture_output=True,check=True)
        adb('shell','rm','-f','/sdcard/Download/'+filename)
    result['scope']='Actual editor and Android document picker in same host; own raw Frida Java/Native script; standard PC handover; no supplied-APK business calls.'
    return result

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--serial',required=True);parser.add_argument('--output',type=Path,required=True);args=parser.parse_args();args.output.parent.mkdir(parents=True,exist_ok=True)
    try:result=verify(args.serial,args.output)
    except Exception as error:result={'passed':False,'error':str(error),'traceback':traceback.format_exc()}
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8');print(json.dumps({k:v for k,v in result.items() if k!='evidence'},ensure_ascii=True,indent=2))
    if not result['passed']:raise SystemExit(1)
