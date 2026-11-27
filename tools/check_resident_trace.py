"""Exact resident Trace results, budgets, handover and real script/SO cleanup on our fixture."""
import argparse
import json
from pathlib import Path
import subprocess
import time
import traceback
from engine_client import EngineClient
from fixture_control import start_fixture, PACKAGE
from scoped_trace import verify_trace

HOST='top.niunaijun.blackbox'
DIRECTORY='/data/user/0/'+HOST+'/blackbox/data/user/0/'+PACKAGE+'/files/'

def verify(serial):
    import frida
    if frida.__version__!='16.7.19':raise RuntimeError('Use frida==16.7.19')
    checks,evidence={},{}
    session=script=device=api=legacy=None
    port=None;copied=None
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
            time.sleep(.02)
        raise AssertionError('wait timed out: '+str(last)[:900])
    def read():return json.loads(adb('exec-out','run-as',HOST,'cat',DIRECTORY+'nativeengine-resident-state.json'))
    def connect():
        nonlocal session,script,api
        session=device.attach(pid)
        script=session.create_script((Path(__file__).parent/'scripts/resident-client.js').read_text(encoding='utf-8'),runtime='qjs')
        script.load();api=script.exports_sync;api.takeover()
    def rpc(method,p=None):return api.request(method,p or {})
    def task(id):return next(t for t in api.status()['tasks'] if t['task_id']==id)
    def start(symbol='fixture_trace',**options):
        return rpc('task.start',{'kind':'native.trace','instance_id':copied['instance_id'],'symbol':symbol,
                                'duration_ms':60000,'max_ms':500,'max_blocks':8192,'max_samples':32,**options})['task_id']
    def ready(id):return until(lambda:task(id),lambda t:t['state']=='running')
    def done(id):return until(lambda:task(id),lambda t:t['state'] in {'completed','stopped','failed'} and t['script_id']==0 and not t['binding_held'])
    def call(symbol,*values,wait=True):
        call_id=rpc('call.submit',{'instance_id':copied['instance_id'],'symbol':symbol,'return':'i32',
                                  'arguments':[{'type':'i32','value':v} for v in values]})['call_id']
        if not wait:return call_id
        row=until(lambda:rpc('call.status',{'call_id':call_id}),lambda c:c['state']=='succeeded')
        rpc('call.release',{'call_id':call_id});return row['value']
    def full(id):
        row=rpc('task.trace',{'task_id':id,'limit':32});samples=[];page=row
        while True:
            stopped=page['events'].get('scoped-trace-stopped')
            if stopped is not None:
                check('page_limit_'+id+':'+str(page['offset']),len(stopped['samples'])<=32)
                samples+=stopped['samples']
            if page['next_offset'] is None:break
            page=rpc('task.trace',{'task_id':id,'limit':32,'offset':page['next_offset']})
        if 'scoped-trace-stopped' in row['events']:row['events']['scoped-trace-stopped']['samples']=samples
        return row
    def verify_result(label,id,reason):
        row=full(id);config=task(id)['config']['trace']
        events=[{'message':{'payload':p}} for p in row['events'].values()]
        for name,value in verify_trace(events,config).items():check(label+':'+name,value)
        check(label+':stop_reason',row['events']['scoped-trace-stopped']['reason']==reason)
        check(label+':actual_script_unload',row['script_unloaded'] and row['cleanup_requested'] and row['returned'])
        check(label+':gc_marker_not_falsely_confirmed',row['events']['scoped-trace-cleaned']['native_collection_confirmed'] is False)
        summary=task(id)['trace']['events']['scoped-trace-stopped']
        check(label+':snapshot_has_count_without_large_samples','samples' not in summary and summary['sample_count']==row['total_samples'])
        evidence[label]=row
        return row
    def rejects(name,fragment,method,p):
        try:rpc(method,p)
        except Exception as error:check(name,fragment in str(error));evidence[name]=str(error)[:1000];return
        check(name,False)
    previous=subprocess.run(['adb','-s',serial,'shell','run-as',HOST,'cat',DIRECTORY+'nativeengine-resident.json'],capture_output=True)
    prior=previous.stdout if previous.returncode==0 else None
    def write(value):subprocess.run(['adb','-s',serial,'shell','run-as',HOST,'sh','-c','"cat > '+DIRECTORY+'nativeengine-resident.json"'],input=value,capture_output=True,check=True)
    try:
        write(json.dumps({'package':PACKAGE,'process':PACKAGE,'enabled':True}).encode())
        pid,_=start_fixture(serial);result['pid']=pid
        state=until(read,lambda x:x.get('pid')==pid and x['status']=='active')
        endpoint=state['endpoint'];port=int(adb('forward','tcp:0','tcp:'+str(endpoint['port'])).strip())
        device=frida.get_device_manager().add_remote_device('127.0.0.1:'+str(port),token=endpoint['token'])
        connect();legacy=EngineClient(serial,pid)
        check('resident_trace_capability',legacy.info['runtime_revision']>=7 and legacy.info['capabilities']['resident_native_trace'])
        original=rpc('modules',{'name':'libengine_fixture.so'})['instances'];check('one_initial_fixture_mapping',len(original)==1);original=original[0]
        loaded=legacy.call('module.load',{'path':original['path']})['module']
        copied=next(m for m in rpc('modules',{'name':'libengine_fixture.so'})['instances'] if m['instance_id']!=original['instance_id'])
        java=rpc('task.start',{'kind':'java.observe','class_name':PACKAGE+'.Fixture','method':'javaValue','argument_types':['int'],'duration_ms':60000})['task_id']
        native=rpc('task.start',{'kind':'native.observe','instance_id':original['instance_id'],'symbols':['fixture_add'],'duration_ms':60000})['task_id']
        for label,options,rounds,reason in [('return',{},10,'return'),('blocks',{'max_blocks':3,'max_samples':2},10,'block_budget'),('capacity',{'max_samples':128},100,'return')]:
            trace=start(**options);ready(trace)
            check(label+':typed_call_preserved',call('fixture_trace',rounds)==rounds*(rounds-1)//2)
            terminal=done(trace);row=verify_result(label,trace,reason)
            check(label+':exact_copy',row['events']['scoped-trace-enter']['module']['base']==copied['base']!=original['base'])
            if label=='blocks':check('exact_three_target_blocks',row['events']['scoped-trace-stopped']['target_blocks']==3)
            if label=='capacity':check('all_128_samples_read_in_pages',len(row['events']['scoped-trace-stopped']['samples'])==128)
            check(label+':other_observers_continue',task(java)['state']==task(native)['state']=='running')
        print('resident return/block/sample Trace cases passed',flush=True)

        valid={'kind':'native.trace','instance_id':copied['instance_id'],'symbol':'fixture_trace'}
        for name,params,fragment in [('blocks',{'max_blocks':8193},'max_blocks'),('samples',{'max_samples':129},'max_samples'),('time',{'max_ms':501},'max_ms'),('time_type',{'max_ms':'20'},'max_ms')]:
            rejects('invalid_trace_'+name,fragment,'task.start',{**valid,**params})
        rejects('trace_requires_own_export','SYMBOL_NOT_FOUND','task.start',{**valid,'symbol':'malloc'})
        check('failed_trace_start_releases_private_pin',api.status()['native_observer_bindings']==1)
        rejects('java_task_is_not_trace','STALE_TRACE','task.trace',{'task_id':java})
        armed=start('fixture_gate_wait');ready(armed)
        rejects('one_resident_trace_only','TASK_BUSY','task.start',valid)
        rejects('trace_page_bound','limit','task.trace',{'task_id':armed,'limit':33})
        rejects('trace_page_offset_bound','offset','task.trace',{'task_id':armed,'offset':1})
        rpc('task.stop',{'task_id':armed});cancelled=done(armed);empty=full(armed)
        check('cancel_before_entry_releases_script_and_pin',cancelled['state']=='stopped' and empty['script_unloaded'])
        check('cancel_before_entry_records_no_execution',not empty['claimed'] and not empty['events'] and empty['total_samples']==0)

        call('fixture_gate_reset',24)
        manual=start('fixture_gate_wait');ready(manual)
        waiting=call('fixture_gate_wait',24,30000,wait=False)
        until(lambda:task(manual),lambda t:t['trace']['active'])
        rpc('task.stop',{'task_id':manual})
        stopping=until(lambda:task(manual),lambda t:t['state']=='stopping' and 'scoped-trace-stopped' in t['trace']['events'])
        check('manual_stop_does_not_finish_function',not stopping['trace']['returned'] and stopping['binding_held'] and stopping['script_id']>0)
        check('control_alive_while_trace_drains',rpc('call.list')['executor']['process_outstanding']==1)
        check('release_gate_while_stopping',call('fixture_gate_release',24)==0)
        returned=until(lambda:rpc('call.status',{'call_id':waiting}),lambda c:c['state']=='succeeded');rpc('call.release',{'call_id':waiting})
        check('manual_stop_preserves_function_result',returned['value']==1024)
        done(manual);verify_result('manual',manual,'manual')
        print('resident cancel/manual in-flight stop passed',flush=True)

        call('fixture_gate_reset',25)
        pending=start('fixture_gate_wait',max_ms=20);ready(pending)
        before=api.status();script_id=task(pending)['script_id']
        legacy.call('module.unload',{'module':loaded});legacy.close();legacy=None
        script.unload();session.detach();script=session=api=None
        after=until(read,lambda x:x['controller']=='phone')
        kept=next(t for t in after['tasks'] if t['task_id']==pending)
        check('armed_trace_survives_pc_disconnect',kept['state']=='running' and kept['binding_held'] and not kept['trace']['claimed'])
        connect()
        check('reconnect_same_runtime_trace_script',api.status()['runtime_id']==before['runtime_id'] and task(pending)['script_id']==script_id)
        check('trace_pin_alone_keeps_copy_after_disconnect',any(m['instance_id']==copied['instance_id'] for m in rpc('modules',{'name':'libengine_fixture.so'})['instances']))
        waiting=call('fixture_gate_wait',25,30000,wait=False)
        timed=until(lambda:task(pending),lambda t:t['state']=='stopping' and t['trace']['cleanup_requested'])
        check('time_budget_stops_recording_before_return',not timed['trace']['active'] and not timed['trace']['returned'] and timed['script_id']>0 and timed['binding_held'])
        check('time_budget_does_not_cancel_target_call',rpc('call.status',{'call_id':waiting})['state']=='running')
        call('fixture_gate_release',25)
        returned=until(lambda:rpc('call.status',{'call_id':waiting}),lambda c:c['state']=='succeeded');rpc('call.release',{'call_id':waiting})
        check('time_budget_preserves_function_result',returned['value']==1025)
        done(pending);verify_result('time',pending,'time_budget')
        until(lambda:rpc('modules',{'name':'libengine_fixture.so'})['instances'],lambda rows:all(m['instance_id']!=copied['instance_id'] for m in rows))
        check('copy_unmaps_after_real_trace_and_function_cleanup',True)
        for id in [java,native]:rpc('task.stop',{'task_id':id});done(id)
        final=api.status();calls=rpc('call.list')
        check('all_scripts_and_private_bindings_released',final['native_observer_bindings']==0 and all(t['script_id']==0 and not t['binding_held'] for t in final['tasks']))
        check('all_calls_and_execution_leases_released',not calls['calls'] and calls['executor']['native_call_leases']==calls['executor']['process_outstanding']==0)
        check('no_runtime_error_or_event_drops',final['error'] is None and final['events_dropped']==0)
        evidence['final']=api.relinquish();check('phone_control_restored',evidence['final']['controller']=='phone')
        result['passed']=all(checks.values())
    except Exception as error:result.update(error=str(error),traceback=traceback.format_exc())
    finally:
        if legacy is not None:
            try:legacy.close()
            except Exception:pass
        if api is not None:
            try:
                api.takeover()
                if copied is not None and any(m['instance_id']==copied['instance_id'] for m in rpc('modules',{'name':'libengine_fixture.so'})['instances']):
                    for id in [24,25]:call('fixture_gate_release',id)
                for row in api.status()['tasks']:
                    if row['script_id']>0:rpc('task.stop',{'task_id':row['task_id']});done(row['task_id'])
                for row in rpc('call.list')['calls']:
                    until(lambda:rpc('call.status',{'call_id':row['call_id']}),lambda c:c['resources_released'])
                    rpc('call.release',{'call_id':row['call_id']})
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
        else:write(prior)
    result['scope']='Own bounded fixture exports only; actual Gum Stalker, native sink and namespace copy; no hard cancellation or crash isolation.'
    return result

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--serial',required=True);parser.add_argument('--output',type=Path,required=True);args=parser.parse_args()
    try:result=verify(args.serial)
    except Exception as error:result={'passed':False,'error':str(error),'traceback':traceback.format_exc()}
    args.output.parent.mkdir(parents=True,exist_ok=True);args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k!='evidence'},ensure_ascii=True,indent=2))
    if not result['passed']:raise SystemExit(1)
