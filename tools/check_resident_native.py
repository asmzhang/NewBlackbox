"""Resident Native observation: shared ownership, exact mappings and stop during a real call."""
import argparse
import json
from pathlib import Path
import subprocess
import time
import traceback

from engine_client import EngineClient
from fixture_control import start_fixture, PACKAGE

HOST='top.niunaijun.blackbox'
DIRECTORY='/data/user/0/'+HOST+'/blackbox/data/user/0/'+PACKAGE+'/files/'

def verify(serial):
    import frida
    if frida.__version__!='16.7.19':raise RuntimeError('Use frida==16.7.19')
    checks,evidence={},{}
    session=script=device=None
    port=None
    copied=None
    result={'passed':False,'checks':checks,'evidence':evidence,'serial':serial}
    def adb(*args):return subprocess.run(['adb','-s',serial,*args],capture_output=True,check=True).stdout
    def check(name,condition):
        checks[name]=bool(condition)
        if not condition:raise AssertionError(name)
    def until(action,predicate,timeout=10):
        end=time.monotonic()+timeout;last=None
        while time.monotonic()<end:
            last=action()
            if predicate(last):return last
            time.sleep(.02)
        raise AssertionError('wait timed out: '+str(last)[:800])
    def read():
        try:
            return json.loads(adb('exec-out','run-as',HOST,'cat',DIRECTORY+'nativeengine-resident-state.json'))
        except (ValueError, subprocess.CalledProcessError):
            return {}
    def connect():
        nonlocal session,script,api
        session=device.attach(pid)
        script=session.create_script((Path(__file__).parent/'scripts/resident-client.js').read_text(encoding='utf-8'),runtime='qjs')
        script.load();api=script.exports_sync;api.takeover()
    def rpc(method,params=None):return api.request(method,params or {})
    def task(id):return next(t for t in api.status()['tasks'] if t['task_id']==id)
    def start(instance,symbols,**options):return rpc('task.start',{'kind':'native.observe','instance_id':instance,'symbols':symbols,'duration_ms':60000,**options})['task_id']
    def ready(id):return until(lambda:task(id),lambda t:t['state']=='running')
    def stop(id):
        rpc('task.stop',{'task_id':id})
        return until(lambda:task(id),lambda t:t['state'] in {'stopped','completed','failed'} and t['script_id']==0 and not t['binding_held'])
    def call(instance,symbol,*values,wait=True):
        call_id=rpc('call.submit',{'instance_id':instance,'symbol':symbol,'return':'i32',
                                 'arguments':[{'type':'i32','value':v} for v in values]})['call_id']
        if not wait:return call_id
        done=until(lambda:rpc('call.status',{'call_id':call_id}),lambda c:c['state'] in {'succeeded','failed','cancelled'})
        rpc('call.release',{'call_id':call_id})
        if done['state']!='succeeded':raise AssertionError(done)
        return done['value']
    def rejects(name,fragment,config):
        try:rpc('task.start',config)
        except Exception as error:
            evidence[name]=str(error)[:1500];check(name,fragment in str(error));return
        check(name,False)
    previous=subprocess.run(['adb','-s',serial,'shell','run-as',HOST,'cat',DIRECTORY+'nativeengine-resident.json'],capture_output=True)
    prior=previous.stdout if previous.returncode==0 else None
    def write_profile(value):
        subprocess.run(['adb','-s',serial,'shell','run-as',HOST,'sh','-c','"cat > '+DIRECTORY+'nativeengine-resident.json"'],input=value,capture_output=True,check=True)
    api=None
    try:
        write_profile(json.dumps({'package':PACKAGE,'process':PACKAGE,'enabled':True}).encode())
        pid,_=start_fixture(serial);result['pid']=pid
        state=until(read,lambda x:x.get('pid')==pid and x.get('status')=='active')
        endpoint=state['endpoint'];port=int(adb('forward','tcp:0','tcp:'+str(endpoint['port'])).strip())
        device=frida.get_device_manager().add_remote_device('127.0.0.1:'+str(port),token=endpoint['token'])
        connect()
        with EngineClient(serial,pid) as legacy:
            check('runtime_supports_resident_native_observer',legacy.info['runtime_revision']>=6 and legacy.info['capabilities']['resident_native_observer'])
        original=rpc('modules',{'name':'libengine_fixture.so'})['instances']
        check('one_initial_fixture_mapping',len(original)==1);original=original[0]
        java=rpc('task.start',{'kind':'java.observe','class_name':PACKAGE+'.Fixture','method':'javaValue','argument_types':['int'],'duration_ms':60000})['task_id']
        native=start(original['instance_id'],['fixture_add']);ready(java);ready(native)
        until(lambda:task(native),lambda t:t['observed_calls']>=2)
        until(lambda:task(java),lambda t:t['observed_calls']>=2)
        check('java_and_native_observers_run_together',task(native)['binding_held'] and task(java)['state']=='running')
        check('native_config_contains_exact_mapping',task(native)['config']['symbols'][0]['base']==original['base'])
        check('private_binding_id_not_published','binding' not in task(native)['config']['symbols'][0])
        check('native_hook_preserves_known_result',call(original['instance_id'],'fixture_add',20,22)==42)
        before=task(native)
        rejects('duplicate_native_observer_rejected','TASK_BUSY',{'kind':'native.observe','instance_id':original['instance_id'],'symbols':['fixture_add']})
        check('duplicate_request_does_not_reinstall_hook',task(native)['script_id']==before['script_id'])
        final=stop(native)
        check('native_stop_unloads_script_and_releases_binding',final['state']=='stopped' and api.status()['native_observer_bindings']==0)
        count=task(java)['observed_calls'];until(lambda:task(java),lambda t:t['observed_calls']>count)
        check('stopping_native_keeps_java_observer_running',True)
        frozen=task(native)['received'];call(original['instance_id'],'fixture_add',20,22)
        check('stopped_native_hook_produces_no_more_events',task(native)['received']==frozen)
        print('shared tasks and native stop passed',flush=True)

        valid={'kind':'native.observe','instance_id':original['instance_id'],'symbols':['fixture_add']}
        rejects('empty_symbols_rejected','1..32',{**valid,'symbols':[]})
        rejects('duplicate_symbol_names_rejected','distinct',{**valid,'symbols':['fixture_add','fixture_add']})
        rejects('sample_limit_rejected','max_samples',{**valid,'max_samples':257})
        rejects('duration_type_rejected','duration_ms',{**valid,'duration_ms':'1000'})
        rejects('duration_limit_rejected','duration_ms',{**valid,'duration_ms':300001})
        rejects('unknown_instance_rejected','STALE_INSTANCE',{**valid,'instance_id':'stale'})
        rejects('unknown_symbol_rejected','SYMBOL_NOT_FOUND',{**valid,'symbols':['not_a_fixture_export']})
        rejects('dependency_symbol_rejected','SYMBOL_NOT_FOUND',{**valid,'symbols':['malloc']})
        check('failed_starts_leave_no_native_bindings',api.status()['native_observer_bindings']==0)
        check('failed_starts_keep_java_observer',task(java)['state']=='running')
        window=start(original['instance_id'],['fixture_add'],duration_ms=1000,max_samples=2)
        ready(window)
        for _ in range(4):call(original['instance_id'],'fixture_add',20,22)
        ended=until(lambda:task(window),lambda t:t['state']=='completed' and t['script_id']==0 and not t['binding_held'])
        check('window_completion_releases_hook_and_binding',ended['reason']=='window')
        check('sample_limit_counts_without_extra_samples',ended['observed_calls']==2 and ended['details']['counts']['fixture_add']>=4)
        limited=start(original['instance_id'],['fixture_add'],max_calls=2)
        ready(limited)
        for _ in range(2):call(original['instance_id'],'fixture_add',20,22)
        ended=until(lambda:task(limited),lambda t:t['state']=='completed' and t['script_id']==0 and not t['binding_held'])
        check('call_limit_completion_releases_hook_and_binding',ended['reason']=='call_limit' and ended['details']['counts']['fixture_add']>=2)
        print('validation, sampling and bounded completion passed',flush=True)

        with EngineClient(serial,pid) as legacy:
            before=rpc('modules',{'name':'libengine_fixture.so'})['instances']
            loaded=legacy.call('module.load',{'path':original['path']})['module']
            copied=next(m for m in rpc('modules',{'name':'libengine_fixture.so'})['instances'] if m['instance_id'] not in {x['instance_id'] for x in before})
            copy_task=start(copied['instance_id'],['fixture_gate_wait']);ready(copy_task)
            legacy.call('module.unload',{'module':loaded})
        check('resident_binding_alone_keeps_separate_copy_mapped',any(m['instance_id']==copied['instance_id'] for m in rpc('modules',{'name':'libengine_fixture.so'})['instances']))
        call(original['instance_id'],'fixture_add',20,22)
        check('observer_does_not_match_other_namespace',task(copy_task)['observed_calls']==0)
        saved=api.status();script.unload();session.detach();script=session=None;api=None
        after=until(read,lambda x:x.get('controller')=='phone')
        row=next(t for t in after['tasks'] if t['task_id']==copy_task)
        check('copy_observer_and_pin_survive_pc_disconnect',row['state']=='running' and row['binding_held'])
        connect()
        check('reconnect_uses_same_runtime_task_and_script',api.status()['runtime_id']==saved['runtime_id'] and task(copy_task)['script_id']==row['script_id'])
        check('copy_mapping_survives_pc_disconnect',any(m['instance_id']==copied['instance_id'] for m in rpc('modules',{'name':'libengine_fixture.so'})['instances']))
        call(copied['instance_id'],'fixture_gate_reset',24)
        waiting=call(copied['instance_id'],'fixture_gate_wait',24,30000,wait=False)
        until(lambda:task(copy_task),lambda t:t['observed_calls']==1)
        rpc('task.stop',{'task_id':copy_task})
        stopping=until(lambda:task(copy_task),lambda t:t['state']=='stopping' and t.get('details',{}).get('in_flight')==1)
        check('inflight_stop_keeps_script_and_binding',stopping['script_id']>0 and stopping['binding_held'])
        started=time.monotonic();live=rpc('call.list')
        check('resident_control_responds_during_inflight_stop',time.monotonic()-started<1.5 and live['executor']['process_outstanding']==1)
        rejects('stopping_native_observer_cannot_be_replaced','TASK_BUSY',valid)
        check('inflight_copy_still_mapped',any(m['instance_id']==copied['instance_id'] for m in rpc('modules',{'name':'libengine_fixture.so'})['instances']))
        check('release_function_can_execute_while_observer_stops',call(copied['instance_id'],'fixture_gate_release',24)==0)
        returned=until(lambda:rpc('call.status',{'call_id':waiting}),lambda c:c['state']=='succeeded')
        rpc('call.release',{'call_id':waiting})
        stopped=until(lambda:task(copy_task),lambda t:t['state']=='stopped' and t['script_id']==0 and not t['binding_held'])
        check('stop_waited_for_real_return',returned['value']==1024 and stopped['details']['in_flight']==0)
        until(lambda:rpc('modules',{'name':'libengine_fixture.so'})['instances'],lambda rows:all(m['instance_id']!=copied['instance_id'] for m in rows))
        check('copy_unmaps_after_callback_script_and_call_finish',True)
        check('observer_bindings_released_while_java_observer_remains',api.status()['native_observer_bindings']==0 and task(java)['script_id']>0)
        rejects('unloaded_copy_instance_is_stale','STALE_INSTANCE',{**valid,'instance_id':copied['instance_id']})
        final_java=stop(java)
        check('java_observer_stops_independently',final_java['state']=='stopped')
        final=api.status();calls=rpc('call.list')
        check('all_native_observer_bindings_released',final['native_observer_bindings']==0)
        check('all_task_scripts_unloaded',all(t['script_id']==0 and not t['binding_held'] for t in final['tasks']))
        check('all_async_calls_and_leases_released',not calls['calls'] and calls['executor']['process_outstanding']==calls['executor']['native_call_leases']==0)
        check('no_event_drops_or_runtime_error',final['events_dropped']==0 and final['error'] is None)
        check('original_native_behavior_preserved',call(original['instance_id'],'fixture_add',20,22)==42)
        evidence.update(original=original,copied=copied,stopping=stopping,stopped=stopped,final=api.relinquish())
        check('control_returned_to_phone',evidence['final']['controller']=='phone')
        result['passed']=all(checks.values())
    except Exception as error:result.update(error=str(error),traceback=traceback.format_exc())
    finally:
        if api is not None:
            try:
                api.takeover()
                if copied is not None and any(m['instance_id']==copied['instance_id'] for m in rpc('modules',{'name':'libengine_fixture.so'})['instances']):
                    call(copied['instance_id'],'fixture_gate_release',24)
                for row in api.status()['tasks']:
                    if row['script_id']>0:stop(row['task_id'])
                for row in rpc('call.list')['calls']:
                    done=until(lambda:rpc('call.status',{'call_id':row['call_id']}),lambda c:c['resources_released'])
                    rpc('call.release',{'call_id':done['call_id']})
                api.relinquish()
            except Exception as error:result['cleanup_error']=str(error);result['passed']=False
        if script is not None:
            try:script.unload()
            except Exception:pass
        if session is not None:
            try:session.detach()
            except Exception:pass
        if port is not None:adb('forward','--remove','tcp:'+str(port))
        if prior is None:adb('shell','run-as',HOST,'rm','-f',DIRECTORY+'nativeengine-resident.json')
        else:write_profile(prior)
    result['scope']='Only own fixture exports/standard-library metadata; real Native hooks, physical SO mappings and bounded calls; no hard cancellation or crash isolation.'
    return result

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--serial',required=True);parser.add_argument('--output',type=Path,required=True);args=parser.parse_args()
    try:result=verify(args.serial)
    except Exception as error:result={'passed':False,'error':str(error),'traceback':traceback.format_exc()}
    args.output.parent.mkdir(parents=True,exist_ok=True);args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k!='evidence'},ensure_ascii=True,indent=2))
    if not result['passed']:raise SystemExit(1)
