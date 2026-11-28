"""Actual NewBlackbox phone UI -> standard Frida client -> phone takeover/stop."""
import argparse
import json
from pathlib import Path
import re
import shlex
import subprocess
import time
import traceback
import xml.etree.ElementTree as ET

from checklib import dump_ui, hide_keyboard, scroll_to, set_field

HOST='top.niunaijun.blackbox'
PACKAGE='dev.nativeengine.fixture'
DIRECTORY='/data/user/0/'+HOST+'/blackbox/data/user/0/'+PACKAGE+'/files/'


def verify(serial,output,kind='java'):
    import frida
    if frida.__version__!='16.7.19': raise RuntimeError('Use frida==16.7.19')
    checks,evidence={},{}
    remote=session=script=None
    port=None
    sampling_restore=None
    final_result={}
    output.parent.mkdir(parents=True,exist_ok=True)
    def adb(*args,binary=False):
        raw=subprocess.run(['adb','-s',serial,*args],capture_output=True,check=True).stdout;return raw if binary else raw.decode('utf-8','replace')
    def check(name,condition):
        checks[name]=bool(condition)
        if not condition:raise AssertionError(name)
    def ui():
        return dump_ui(adb,'/data/local/tmp/phone-analysis-ui.xml')
    def find(text=None,desc=None,contains=None,resource=None,timeout=10):
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            for n in ui().iter('node'):
                if text is not None and n.get('text')!=text:continue
                if desc is not None and n.get('content-desc')!=desc:continue
                if contains is not None and contains not in n.get('text',''):continue
                if resource is not None and n.get('resource-id')!=PACKAGE+':id/'+resource:continue
                if n.get('enabled')=='false':continue
                return n
        raise AssertionError('UI node missing: '+str((text,desc,contains)))
    def tap(**query):
        try:n=find(**query)
        except AssertionError:  # a raised IME clips the page on API 29
            hide_keyboard(adb)
            n=scroll_to(adb,find,**query)
        left,top,right,bottom=map(int,re.findall(r'\d+',n.get('bounds','')))
        adb('shell','input','tap',str((left+right)//2),str((top+bottom)//2))
    def enter(desc,text):
        # Same API-29 constraints as check_phone_scripts.enter: no `input
        # keycombination`, the IME rewrites ASCII punctuation unless disabled,
        # and the field may still hold a long default, so clear by its length.
        check('field_'+desc,set_field(adb,tap,find,text,desc=desc)==text.rstrip())
    def read():return json.loads(adb('exec-out','run-as',HOST,'cat',DIRECTORY+'nativeengine-resident-state.json'))
    def until(action,predicate,timeout=12):
        end=time.monotonic()+timeout;last=None
        while time.monotonic()<end:
            try:last=action()
            except (json.JSONDecodeError,subprocess.CalledProcessError):time.sleep(.1);continue
            if predicate(last):return last
            time.sleep(.1)
        raise AssertionError('Wait timed out: '+str(last)[:700])
    def open_phone():
        adb('shell','am','start','-W','-n',HOST+'/top.niunaijun.blackboxa.view.main.MainActivity')
        if not any(n.get('content-desc')=='选择目标应用' for n in ui().iter('node')):
            tap(desc='更多选项');tap(text='分析会话')
        find(desc='选择目标应用')
        if PACKAGE not in find(desc='选择目标应用').get('text',''):
            tap(desc='选择目标应用');tap(contains=PACKAGE)
        workspace=find(desc='选择工作区')
        if not any(n.get('text')=='观察预设' for n in workspace.iter('node')):
            tap(desc='选择工作区');tap(text='观察预设')
        choice='Native Trace' if kind=='trace' else 'Native 函数' if kind=='native' else 'Java 方法'
        selector=find(desc='选择观察类型')
        if not any(n.get('text')==choice for n in selector.iter('node')):
            tap(desc='选择观察类型');tap(text=choice)
    def screenshot(name):
        path=output.with_name(output.stem+'-'+name+'.png');path.write_bytes(adb('exec-out','screencap','-p',binary=True));return str(path)
    def open_diagnostics():
        tap(desc='打开分析目标')
        if not any(n.get('resource-id')==PACKAGE+':id/toggle_sampling' for n in ui().iter('node')):
            find(text='纸页');tap(resource='open_tools')
        find(resource='toggle_sampling')
    # This dedicated test target owns its profile. Other targets are untouched.
    adb('shell','run-as',HOST,'rm','-f',DIRECTORY+'nativeengine-resident.json')
    adb('shell','am','force-stop',HOST)
    try:
        open_phone()
        check('phone_entry_in_same_host',True)
        tap(desc='启用并启动目标')
        find(text='纸页')
        runtime=json.loads(adb('exec-out','run-as',HOST,'cat',DIRECTORY+'nativeengine-runtime-probe.json'))['events'][-1]
        pid=runtime['pid']
        state=until(read,lambda x:x.get('pid')==pid and x['status'] in {'active','failed'})
        check('phone_enabled_runtime_without_pc',state['status']=='active' and state['controller']=='phone')
        check('profile_written_by_phone_ui',json.loads(adb('exec-out','run-as',HOST,'cat',DIRECTORY+'nativeengine-resident.json'))['enabled'])
        if kind=='trace':
            tap(resource='open_tools')
            sampling_restore=find(resource='toggle_sampling').get('text')=='暂停持续采样'
            if sampling_restore:tap(resource='toggle_sampling')
            check('sampling_paused_before_trace',find(resource='toggle_sampling').get('text')=='开启持续采样')
            tap(text='返回笔记');find(text='纸页')
        open_phone();tap(desc='刷新分析会话')
        find(contains='运行中 · 手机控制')
        check('phone_binder_status',True)
        tap(desc='选择观察窗口');tap(text='5 分钟')
        if kind in ('native','trace'):
            enter('analysis_native_module','libengine_fixture.so');tap(desc='刷新 SO 实例');find(contains='已找到 1 个 SO 实例')
            if kind=='trace':enter('analysis_trace_symbol','fixture_trace')
            else:enter('analysis_native_symbols','["fixture_add"]')
            check('phone_lists_actual_so_instance',any('libengine_fixture.so' in n.get('text','') and 'instance-' in n.get('text','') for n in ui().iter('node')))
        else:
            enter('analysis_class',PACKAGE+'.Fixture');enter('analysis_method','javaValue');enter('analysis_arguments','["int"]')
        tap(desc='开始观察')
        state=until(read,lambda x:x.get('pid')==pid and x['tasks'] and x['tasks'][0]['state']=='running')
        task_id=state['tasks'][0]['task_id']
        check('phone_started_observer',state['tasks'][0]['started_by']=='phone')
        check('phone_started_selected_kind',state['tasks'][0]['kind']==('native.trace' if kind=='trace' else kind+'.observe'))
        check('phone_requested_observation_window',state['tasks'][0]['duration_ms']==300000)
        tap(desc='刷新分析会话');evidence['phone_before_pc']=screenshot('phone-started')
        tap(desc='打开分析目标');find(text='纸页')
        if kind=='trace':
            state=until(read,lambda x:x['tasks'][0]['state']=='running')
            check('phone_armed_trace_before_entry',not state['tasks'][0]['trace']['claimed'] and state['tasks'][0]['binding_held'])
            limits=state['tasks'][0]['config']['trace'];check('phone_trace_limits_applied',(limits['max_blocks'],limits['max_samples'],limits['max_ms'])==(2048,32,100))
        else:
            state=until(read,lambda x:x['tasks'][0]['received']>=4)
            check('normal_app_natural_calls_observed',True)
        endpoint=state['endpoint'];port=int(adb('forward','tcp:0','tcp:'+str(endpoint['port'])).strip())
        remote=frida.get_device_manager().add_remote_device('127.0.0.1:'+str(port),token=endpoint['token'])
        session=remote.attach(pid)
        script=session.create_script((Path(__file__).parent/'scripts/resident-client.js').read_text(encoding='utf-8'),runtime='qjs')
        script.load();api=script.exports_sync
        check('official_python_same_phone_task',api.status()['tasks'][0]['task_id']==task_id)
        check('readonly_pc_does_not_steal_control',api.status()['controller']=='phone')
        taken=api.takeover();check('pc_takeover_same_runtime',taken['runtime_id']==state['runtime_id'])
        open_phone();tap(desc='刷新分析会话');find(contains='运行中 · PC 控制')
        check('phone_shows_pc_control',True);evidence['pc_control']=screenshot('pc-control')
        tap(desc='刷新 SO 实例' if kind in ('native','trace') else '开始观察');find(contains='CONTROL_REQUIRED')
        check('phone_request_rejected_while_pc_controls',len(api.status()['tasks'])==1)
        tap(desc='打开分析目标');find(text='纸页')
        script.unload();session.detach();script=session=None
        after=until(read,lambda x:x['controller']=='phone',timeout=10)
        check('unexpected_pc_disconnect_returns_control',after['controller']=='phone')
        check('same_task_survives_disconnect',after['tasks'][0]['task_id']==task_id and after['tasks'][0]['state']=='running')
        count=after['tasks'][0]['received']
        if kind=='trace':check('armed_trace_continues_after_pc_disappears',after['tasks'][0]['binding_held'] and not after['tasks'][0]['trace']['claimed'])
        else:
            until(read,lambda x:x['tasks'][0]['received']>count)
            check('task_continues_after_pc_disappears',True)
        open_phone();tap(desc='刷新分析会话');find(contains='运行中 · 手机控制')
        check('phone_sees_same_task_after_disconnect',task_id in find(desc='分析会话详情').get('text',''))
        tap(desc='停止观察')
        final=until(read,lambda x:x['tasks'][0]['state']=='stopped' and x['tasks'][0]['script_id']==0)
        check('phone_stops_original_task',final['tasks'][0]['task_id']==task_id)
        if kind in ('native','trace'):
            final=until(read,lambda x:x['native_observer_bindings']==0 and not x['tasks'][0]['binding_held'])
            check('phone_stop_releases_native_binding',True)
            if kind=='trace':check('phone_cancel_before_entry_has_no_trace_events',not final['tasks'][0]['trace']['claimed'] and not final['tasks'][0]['trace']['events'])
            else:check('native_natural_calls_reached_selected_instance',final['tasks'][0]['observed_calls']>0 and final['tasks'][0]['config']['symbols'][0]['symbol']=='fixture_add')
        tap(desc='刷新分析会话');evidence['phone_stopped']=screenshot('phone-stopped')
        if kind=='trace':
            tap(desc='刷新 SO 实例');find(contains='已找到 1 个 SO 实例');tap(desc='开始观察')
            armed=until(read,lambda x:len(x['tasks'])==2 and x['tasks'][-1]['state']=='running')
            second=armed['tasks'][-1]['task_id']
            tap(desc='打开分析目标');find(text='纸页');tap(resource='open_tools');tap(resource='run_checks')
            check('phone_triggered_target_native_trace','循环计算：45' in find(resource='check_result').get('text',''))
            traced=until(read,lambda x:x['tasks'][-1]['task_id']==second and x['tasks'][-1]['state']=='completed' and x['tasks'][-1]['script_id']==0 and not x['tasks'][-1]['binding_held'])
            trace=traced['tasks'][-1]['trace'];stopped=trace['events']['scoped-trace-stopped']
            check('phone_natural_trace_records_blocks',trace['claimed'] and trace['returned'] and stopped['target_blocks']>0 and stopped['reason']=='return')
            check('phone_natural_trace_cleanup_confirmed',trace['cleanup_requested'] and trace['script_unloaded'] and traced['native_observer_bindings']==0)
            open_phone();tap(desc='刷新分析会话')
            check('phone_displays_trace_summary','目标块：' in find(desc='分析会话详情').get('text',''))
            tap(desc='查看 Trace 样本');preview=find(contains='Trace 样本预览').get('text','')
            check('phone_displays_real_block_offsets','→' in preview and second in preview)
            evidence['trace_results']=screenshot('trace-results')
            open_diagnostics()
            if sampling_restore:tap(resource='toggle_sampling')
            check('sampling_restored',find(resource='toggle_sampling').get('text')==('暂停持续采样' if sampling_restore else '开启持续采样'))
            sampling_restore=None;tap(text='返回笔记');find(text='纸页');final=traced
            count=traced['tasks'][-1]['received']
            check('completed_trace_does_not_rearm',read()['tasks'][-1]['received']==count)
        if kind!='trace':tap(desc='打开分析目标');find(text='纸页')
        sample=json.loads(adb('exec-out','run-as',HOST,'cat',DIRECTORY+'instrumentation-sample.json'))
        check('normal_app_results_restored',(sample['java'],sample['native'],sample['trace_result'])==(42,42,45))
        evidence['final']={k:v for k,v in final.items() if k!='endpoint'}
        final_result.update(passed=all(checks.values()),checks=checks,serial=serial,pid=pid,kind=kind,evidence=evidence,
                scope='Phone controls use actual NewBlackbox UI and Binder; PC uses official frida-python; own notebook target only.')
        return final_result
    except Exception as error:
        try:evidence['failure_screen']=screenshot('failure')
        except Exception:pass
        final_result.update(passed=False,checks=checks,evidence=evidence,serial=serial,kind=kind,error=str(error),traceback=traceback.format_exc())
        return final_result
    finally:
        if sampling_restore is not None:
            try:
                open_phone();open_diagnostics()
                enabled=find(resource='toggle_sampling').get('text')=='暂停持续采样'
                if enabled!=sampling_restore:tap(resource='toggle_sampling')
                tap(text='返回笔记')
            except Exception as error:final_result['cleanup_error']=str(error);final_result['passed']=False
        if script is not None:
            try:script.exports_sync.relinquish();script.unload()
            except Exception:pass
        if session is not None:
            try:session.detach()
            except Exception:pass
        if port is not None:adb('forward','--remove','tcp:'+str(port))
        adb('shell','run-as',HOST,'rm','-f',DIRECTORY+'nativeengine-resident.json')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--serial',required=True);parser.add_argument('--output',type=Path,required=True);parser.add_argument('--kind',choices=['java','native','trace'],default='java');args=parser.parse_args()
    try:result=verify(args.serial,args.output,args.kind)
    except Exception as error:result={'passed':False,'error':str(error),'traceback':traceback.format_exc()}
    args.output.parent.mkdir(parents=True,exist_ok=True);args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k!='evidence'},ensure_ascii=True,indent=2))
    if not result['passed']:raise SystemExit(1)
