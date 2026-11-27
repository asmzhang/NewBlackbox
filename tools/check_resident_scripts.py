"""Unwrapped Frida JS in target-owned runtime: APIs, log bounds, detach, errors and unload."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import subprocess
import time
import traceback
from fixture_control import start_fixture, PACKAGE
from engine_client import EngineClient
from scoped_trace import runtime_source, verify_trace

HOST='top.niunaijun.blackbox'
DIRECTORY='/data/user/0/'+HOST+'/blackbox/data/user/0/'+PACKAGE+'/files/'

def verify(serial):
    import frida
    checks,evidence={},{}
    session=adapter=device=api=None;port=None
    result={'passed':False,'checks':checks,'evidence':evidence,'serial':serial}
    def adb(*args):return subprocess.run(['adb','-s',serial,*args],capture_output=True,check=True).stdout
    def check(name,value):
        checks[name]=bool(value)
        if not value:raise AssertionError(name)
    def until(action,predicate,timeout=10):
        end=time.monotonic()+timeout;last=None
        while time.monotonic()<end:
            last=action()
            if predicate(last):return last
            time.sleep(.03)
        raise AssertionError('wait timed out: '+str(last)[:800])
    def read():return json.loads(adb('exec-out','run-as',HOST,'cat',DIRECTORY+'nativeengine-resident-state.json'))
    def connect(takeover=True):
        nonlocal session,adapter,api
        session=device.attach(pid);adapter=session.create_script((Path(__file__).parent/'scripts/resident-client.js').read_text(encoding='utf-8'),runtime='qjs');adapter.load();api=adapter.exports_sync
        if takeover:api.takeover()
    def rpc(method,p=None):return api.request(method,p or {})
    def task(id):return next(t for t in api.status()['tasks'] if t['task_id']==id)
    def start(source,name='raw.js'):return rpc('task.start',{'kind':'script','name':name,'source':source})['task_id']
    def logs(id):
        rows=[];after=0
        while True:
            page=rpc('task.logs',{'task_id':id,'after':after,'limit':16});rows+=page['events']
            if not page['has_more']:return rows
            after=page['next_after']
    def payloads(id):return [e['message'].get('payload',{}) for e in logs(id) if e['message']['type']=='send']
    def event(id,name):return until(lambda:payloads(id),lambda rows:any(isinstance(p,dict) and p.get('event')==name for p in rows))
    def post(id,message,**extra):return rpc('task.post',{'task_id':id,'message':message,**extra})
    def stop(id):return rpc('task.stop',{'task_id':id})
    def rejects(name,fragment,method,p):
        try:rpc(method,p)
        except Exception as error:check(name,fragment in str(error));evidence[name]=str(error)[:800];return
        check(name,False)
    prior=subprocess.run(['adb','-s',serial,'shell','run-as',HOST,'cat',DIRECTORY+'nativeengine-resident.json'],capture_output=True)
    backup=prior.stdout if prior.returncode==0 else None
    def write(data):subprocess.run(['adb','-s',serial,'shell','run-as',HOST,'sh','-c','"cat > '+DIRECTORY+'nativeengine-resident.json"'],input=data,capture_output=True,check=True)
    try:
        write(json.dumps({'package':PACKAGE,'process':PACKAGE,'enabled':True}).encode())
        pid,_=start_fixture(serial);result['pid']=pid
        state=until(read,lambda x:x.get('pid')==pid and x['status']=='active');endpoint=state['endpoint'];port=int(adb('forward','tcp:0','tcp:'+str(endpoint['port'])).strip())
        device=frida.get_device_manager().add_remote_device('127.0.0.1:'+str(port),token=endpoint['token']);connect()
        with EngineClient(serial,pid) as legacy:check('resident_raw_script_capability',legacy.info['runtime_revision']>=8 and legacy.info['capabilities']['resident_user_scripts'])
        source=(Path(__file__).parent/'examples/fixture-direct.js').read_text(encoding='utf-8')
        direct=start(source,'fixture-direct.js');rows=event(direct,'direct-result');values=next(p for p in rows if p.get('event')=='direct-result')
        check('direct_java_jni_nativefunction',values['java']==values['jni']==values['native']==42)
        check('raw_interceptor_and_java_hooks_work',any(p.get('event')=='native-hit' for p in rows) and any(p.get('event')=='java-hit' for p in rows))
        check('raw_console_visible',any(e['message']['type']=='log' for e in logs(direct)))
        check('exact_user_source_hash',task(direct)['config']['source_sha256']==hashlib.sha256(source.encode()).hexdigest())
        check('source_not_copied_into_status','source' not in task(direct)['config'] and 'logs' not in task(direct))
        check('raw_js_does_not_start_legacy_java_service',api.status()['java_script_id']==0)
        rejects('managed_java_conflict_rejected','JAVA_HOOK_CONFLICT','task.start',{'kind':'java.observe','class_name':PACKAGE+'.Fixture','method':'javaGreeting','argument_types':['java.lang.String']})
        instance=rpc('modules',{'name':'libengine_fixture.so'})['instances'][0]
        observer=rpc('task.start',{'kind':'native.observe','instance_id':instance['instance_id'],'symbols':['fixture_trace'],'duration_ms':60000})['task_id']
        stopped=stop(direct);check('unload_returns_actual_zero_script',stopped['script_id']==0 and stopped['state']=='stopped')
        check('unloading_raw_keeps_managed_task',task(observer)['script_id']>0)
        check('stopped_logs_still_readable',bool(logs(direct)))

        source="""let ticks=0;
console.log('raw-console-中文');send({event:'binary'},new Uint8Array([0,1,255]).buffer);
setInterval(()=>send({event:'tick',value:++ticks}),300);
function receive(){recv('command',(message,data)=>{send({event:'echo',value:message.value,data:data===null?0:data.byteLength});receive();});}receive();
setTimeout(()=>{throw new Error('raw-script-boom');},30);
send({event:'engine-task-state',state:'completed',engine_task:'fake'});
"""
        raw=start(source);event(raw,'tick')
        rows=until(lambda:logs(raw),lambda rows:any(e['message']['type']=='error' for e in rows))
        check('runtime_exception_logged_without_unloading',task(raw)['state']=='running' and task(raw)['script_id']>0 and any(e['message']['type']=='error' for e in rows))
        binary=next(e for e in rows if e['message']['type']=='send' and e['message'].get('payload',{}).get('event')=='binary')
        check('binary_send_preserved',base64.b64decode(binary['data_base64'])==bytes([0,1,255]))
        check('raw_messages_do_not_control_lifecycle',task(raw)['state']=='running')
        post(raw,{'type':'command','value':'你好📱'},data_base64=base64.b64encode(b'abcd').decode());rows=event(raw,'echo')
        check('ordinary_recv_post_binary_unicode',any(p.get('event')=='echo' and p['value']=='你好📱' and p['data']==4 for p in rows))
        before=api.status();adapter.unload();session.detach();adapter=session=api=None
        until(read,lambda x:x['controller']=='phone');connect(False)
        check('readonly_logs_do_not_take_control',bool(rpc('task.logs',{'task_id':raw})['events']) and api.status()['controller']=='phone')
        rejects('readonly_post_rejected','CONTROL_REQUIRED','task.post',{'task_id':raw,'message':{'type':'command'}})
        check('raw_script_survives_pc_unload',task(raw)['script_id']>0 and api.status()['runtime_id']==before['runtime_id'])
        before_count=task(raw)['received'];until(lambda:task(raw),lambda t:t['received']>before_count)
        check('timer_continues_without_pc',True);api.takeover();stop(raw)
        count=task(raw)['received'];time.sleep(.4)
        check('no_more_script_events_after_unload',task(raw)['received']==count)
        print('raw Java/Native, logs, messaging and handover passed',flush=True)

        wide=start("const m=Process.enumerateModules().find(m=>m.name==='libengine_fixture.so');const p=m.enumerateExports().find(e=>e.name==='fixture_wide').address;const f=new NativeFunction(p,'int64',['int64']);send({event:'wide',value:f(new Int64('9007199254740993')).toString()});")
        values=event(wide,'wide');check('direct_int64_above_js_safe_integer',next(p['value'] for p in values if p.get('event')=='wide')==str(9007199254740993+0x100000000));stop(wide)

        trace_source=runtime_source()+"""
const module=Process.enumerateModules().find(m=>m.name==='libengine_fixture.so');
const address=module.enumerateExports().find(e=>e.type==='function'&&e.name==='fixture_trace').address;
const tracer=new EngineScopedNativeTrace({module:module.name,path_fragment:module.path,symbol:'fixture_trace',max_blocks:8192,max_samples:128,max_ms:500});
Interceptor.attach(address,{onEnter(){this.owner=tracer.enter(module,'fixture_trace',address);},onLeave(){if(this.owner)tracer.leave();}});
send({event:'raw-trace-ready'});
"""
        raw_trace=start(trace_source,'raw-trace.js');rows=event(raw_trace,'scoped-trace-cleaned')
        trace_events=[{'message':{'payload':p}} for p in rows]
        module=next(p['module'] for p in rows if p.get('event')=='scoped-trace-enter')
        spec={'module':module['name'],'path_fragment':module['path'],'symbol':'fixture_trace','max_blocks':8192,'max_samples':128,'max_ms':500}
        for name,value in verify_trace(trace_events,spec).items():check('raw_trace:'+name,value)
        stop(raw_trace);check('raw_stalker_script_unloaded',task(raw_trace)['script_id']==0)
        evidence['raw_trace']=rows

        valid={'kind':'script','name':'bad.js','source':'function {'}
        rejects('syntax_failure_reported','SCRIPT_COMPILE','task.start',valid)
        rejects('empty_source_rejected','empty','task.start',{**valid,'source':''})
        rejects('nul_source_rejected','NUL','task.start',{**valid,'source':'send(1);\0'})
        rejects('source_over_limit_rejected','limit','task.start',{**valid,'source':'x'*49153})
        exact="send({event:'max-source'});\n//";exact+='x'*(49152-len(exact.encode()))
        maximum=start(exact,'max.js');event(maximum,'max-source');check('exact_48k_source_accepted',task(maximum)['config']['source_bytes']==49152);stop(maximum)
        bulk=start("send({event:'first'});recv('bulk',()=>{for(let i=0;i<100;i++)send({event:'bulk',i,text:'x'.repeat(3000)});send({event:'bulk-end'});});")
        rows=event(bulk,'first');after=logs(bulk)[-1]['sequence'];post(bulk,{'type':'bulk'});event(bulk,'bulk-end')
        page=rpc('task.logs',{'task_id':bulk,'after':after,'limit':16})
        check('log_bytes_bounded_and_gap_reported',page['logs_dropped']>0 and page['gap'])
        check('log_page_response_bounded',len(json.dumps(page,ensure_ascii=False).encode())<=24576 and len(page['events'])<=16)
        check('bulk_tail_retained',any(p.get('event')=='bulk-end' for p in payloads(bulk)));stop(bulk)
        large=start("send({event:'large',text:'x'.repeat(20000)});")
        rows=until(lambda:logs(large),lambda rows:bool(rows));check('oversize_log_has_explicit_preview',rows[0].get('truncated') and 'preview' in rows[0]['message']);stop(large)
        rejects('log_limit_rejected','limit','task.logs',{'task_id':large,'limit':17})
        rejects('negative_log_cursor_rejected','after','task.logs',{'task_id':large,'after':-1})
        rejects('post_stopped_script_rejected','STALE_SCRIPT','task.post',{'task_id':large,'message':{'type':'command'}})
        live=[start('void 0;','current.js')]
        rejects('live_script_count_bounded','SCRIPT_LIMIT','task.start',{'kind':'script','source':'void 0;'})
        for id in live:stop(id)
        stop(observer)
        until(api.status,lambda x:all(t['script_id']==0 for t in x['tasks']))
        java_observer=rpc('task.start',{'kind':'java.observe','class_name':PACKAGE+'.Fixture','method':'javaValue','argument_types':['int'],'duration_ms':60000})['task_id']
        rejects('script_conflict_with_live_java_observer_rejected','JAVA_HOOK_CONFLICT','task.start',{'kind':'script','source':'void 0;'})
        stop(java_observer);until(api.status,lambda x:all(t['script_id']==0 for t in x['tasks']))
        after=api.status();check('all_scripts_unloaded',all(t['script_id']==0 for t in after['tasks']))
        check('no_private_native_pins',after['native_observer_bindings']==0)
        check('core_responsive_after_script_errors',after['error'] is None)
        check('no_transport_event_drops',after['events_dropped']==0)
        baseline=rpc('java',{'operation':'invoke','params':{'class_name':PACKAGE+'.Fixture','method':'javaValue','static':True,'argument_types':['int'],'return_type':'int','arguments':[{'type':'int','value':41}]}})
        check('original_java_hook_restored',baseline['value']['value']==42)
        check('legacy_java_service_available_on_demand',api.status()['java_script_id']>0)
        evidence['final']=api.relinquish();check('phone_control_restored',evidence['final']['controller']=='phone')
        result['passed']=all(checks.values())
    except Exception as error:result.update(error=str(error),traceback=traceback.format_exc())
    finally:
        if api is not None:
            try:
                api.takeover()
                for row in api.status()['tasks']:
                    if row['script_id']>0:stop(row['task_id'])
                api.relinquish()
            except Exception as error:result['cleanup_error']=str(error);result['passed']=False
        if adapter is not None:
            try:adapter.unload()
            except Exception:pass
        if session is not None:
            try:session.detach()
            except Exception:pass
        if port is not None:adb('forward','--remove','tcp:'+str(port))
        if backup is None:adb('shell','run-as',HOST,'rm','-f',DIRECTORY+'nativeengine-resident.json')
        else:write(backup)
    result['scope']='Unwrapped Frida source in own fixture only; raw Java/Native/Interceptor/Stalker and standard send/log/error/post; no hard cancellation or crash isolation.'
    return result

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--serial',required=True);parser.add_argument('--output',type=Path,required=True);args=parser.parse_args()
    try:result=verify(args.serial)
    except Exception as error:result={'passed':False,'error':str(error),'traceback':traceback.format_exc()}
    args.output.parent.mkdir(parents=True,exist_ok=True);args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k!='evidence'},ensure_ascii=True,indent=2))
    if not result['passed']:raise SystemExit(1)
