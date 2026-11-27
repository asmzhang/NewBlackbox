"""Bounded real-function acceptance: cancellation, saturation, handover, object/SO lifetimes."""
import argparse
import json
from pathlib import Path
import subprocess
import time
import traceback

from engine_client import EngineClient, RpcError
from engine_session import TargetSession, JavaWaitTimeout
from fixture_control import start_fixture, PACKAGE

HOST='top.niunaijun.blackbox'
BASE='/data/user/0/'+HOST+'/blackbox/data/user/0/'+PACKAGE+'/files/'
ASYNC=PACKAGE+'.AsyncFixture'
TERMINAL={'succeeded','failed','cancelled'}


def verify(serial, output):
    import frida
    if frida.__version__!='16.7.19': raise RuntimeError('Use the isolated frida==16.7.19 client')
    checks,evidence={},{}
    device=session=agent=control=None
    port=None
    clients=[]
    profile_backup=None
    result={'passed':False,'checks':checks,'evidence':evidence,'serial':serial}
    def adb(*args): return subprocess.run(['adb','-s',serial,*args],capture_output=True,check=True).stdout
    def check(name,condition):
        checks[name]=bool(condition)
        if not condition: raise AssertionError(name)
    def until(action,predicate,timeout=8):
        end=time.monotonic()+timeout;last=None
        while time.monotonic()<end:
            last=action()
            if predicate(last): return last
            time.sleep(.02)
        raise AssertionError('wait timed out: '+str(last)[:500])
    def rejects(name,kind,action):
        try: action()
        except Exception as error:
            evidence[name]=str(error)[:1800];check(name,kind in str(error));return
        check(name,False)
    def saved():
        # The resident controller rewrites this file in place; a concurrent
        # read can observe an empty file for a few milliseconds.
        try:
            return json.loads(adb('exec-out','run-as',HOST,'cat',BASE+'nativeengine-resident-state.json'))
        except (ValueError, subprocess.CalledProcessError):
            return {}
    def rpc(method,params=None):return agent.exports_sync.request(method,params or {})
    def j(operation,params=None):return rpc('java',{'operation':operation,'params':params or {}})
    def args(*values):return [{'type':'int','value':v} for v in values]
    def nargs(*values):return [{'type':'i32','value':v} for v in values]
    def invoke(method,types,returned,arguments):
        return {'class_name':ASYNC,'method':method,'static':True,'argument_types':types,'return_type':returned,'arguments':arguments}
    def jsubmit(method,types,returned,arguments):return j('submit',{'operation':'invoke','params':invoke(method,types,returned,arguments)})['call_id']
    def jstate(id):return j('call.status',{'call_id':id})
    def jdone(id):return until(lambda:jstate(id),lambda x:x['state'] in TERMINAL and ('result' in x or 'error' in x))
    def jrelease(id):return j('call.release',{'call_id':id})
    def nsubmit(id):return rpc('call.submit',{'instance_id':original['instance_id'],'symbol':'fixture_gate_wait','return':'i32','arguments':nargs(id,30000)})['call_id']
    def nstate(id):return rpc('call.status',{'call_id':id})
    def ndone(id):return until(lambda:nstate(id),lambda x:x['state'] in TERMINAL)
    def nrelease(id):return rpc('call.release',{'call_id':id})
    def summary():return rpc('call.list')['executor']
    def gate(kind,op,id):return control.exports_sync.gate(kind,op,id)
    def entered(kind,id):return until(lambda:gate(kind,'state',id),lambda x:(x&255)>0)
    def drained():return until(summary,lambda x:x['process_outstanding']==0 and x['native_call_leases']==0)
    def connect():
        nonlocal session,agent,control
        session=device.attach(pid)
        agent=session.create_script((Path(__file__).parent/'scripts/resident-client.js').read_text(encoding='utf-8'),runtime='qjs');agent.load()
        agent.exports_sync.takeover()
        control=session.create_script((Path(__file__).parent/'scripts/async-fixture-control.js').read_text(encoding='utf-8'),runtime='qjs');control.load()
        until(control.exports_sync.ping,lambda x:x['pid']==pid)
    def disconnect():
        nonlocal session,agent,control
        control.exports_sync.stop();control.unload();agent.unload();session.detach()
        session=agent=control=None
    try:
        prior=subprocess.run(['adb','-s',serial,'shell','run-as',HOST,'cat',BASE+'nativeengine-resident.json'],capture_output=True)
        if prior.returncode==0:profile_backup=prior.stdout
        config={'package':PACKAGE,'process':PACKAGE,'enabled':True}
        subprocess.run(['adb','-s',serial,'shell','run-as',HOST,'sh','-c','"cat > '+BASE+'nativeengine-resident.json"'],input=json.dumps(config).encode(),capture_output=True,check=True)
        pid,_=start_fixture(serial);result['pid']=pid
        state=until(saved,lambda x:x.get('pid')==pid and x.get('status')=='active')
        endpoint=state['endpoint'];port=int(adb('forward','tcp:0','tcp:'+str(endpoint['port'])).strip())
        device=frida.get_device_manager().add_remote_device('127.0.0.1:'+str(port),token=endpoint['token'])
        connect();runtime_id=agent.exports_sync.status()['runtime_id']
        check('actual_self_built_target',control.exports_sync.ping()['pid']==pid)
        cookie=j('invoke',{'class_name':PACKAGE+'.Fixture','method':'nativeInstanceCookie','static':True,'argument_types':[],'return_type':'long','arguments':[]})['value']['value']
        original=next(m for m in rpc('modules',{'name':'libengine_fixture.so'})['instances'] if int(m['base'],16)<=int(cookie)<int(m['base'],16)+m['size'])
        check('fresh_executor_has_no_active_calls',summary()['process_outstanding']==summary()['native_call_leases']==0)
        evidence['original']=original

        # Two occupied Java workers must not block control, JS timers or other hooks.
        for id in [0,1,2,3]:gate('java','reset',id)
        blocking=[jsubmit('waitForRelease',['int','boolean','int'],'int',[*args(id),{'type':'boolean','value':False},*args(30000)]) for id in [0,1]]
        for id in [0,1]:entered('java',id)
        before=control.exports_sync.ping();start=time.monotonic();description=j('describe');latency=time.monotonic()-start
        check('control_responds_with_both_java_workers_blocked',latency<1.5 and description['executor']['process_outstanding']==2)
        until(control.exports_sync.ping,lambda x:x['ticks']>before['ticks']+3 and x['hits']>before['hits'])
        check('gum_timers_and_natural_java_hook_continue',True);evidence['blocked_control_latency_seconds']=latency
        rejects('running_java_result_slot_cannot_be_released','CALL_BUSY',lambda:jrelease(blocking[0]))
        cancelled=j('call.cancel',{'call_id':blocking[0]})
        until(lambda:gate('java','state',0),lambda x:x>>16>0)
        live=jstate(blocking[0]);check('ignored_java_interrupt_remains_running',live['state']=='running' and live['cancel_requested'] and not live['resources_released'])
        queued=jsubmit('waitForRelease',['int','boolean','int'],'int',[*args(2),{'type':'boolean','value':True},*args(30000)])
        check('java_submission_can_be_queued',jstate(queued)['state']=='queued')
        j('call.cancel',{'call_id':queued});qdone=jdone(queued)
        check('queued_java_cancel_has_no_execution',qdone['state']=='cancelled' and qdone['started_ms']==0 and gate('java','state',2)==0)
        check('queued_java_cancel_releases_arguments',qdone['resources_released'] and qdone['error']['kind']=='CALL_CANCELLED');jrelease(queued)
        for id,call in zip([0,1],blocking):
            gate('java','release',id);done=jdone(call)
            check('java_gate_result_'+str(id),done['state']=='succeeded' and done['result']['value']['value']==2000+id)
            check('java_gate_releases_resources_'+str(id),done['resources_released']);jrelease(call)
        gate('java','reset',3)
        cooperative=jsubmit('waitForRelease',['int','boolean','int'],'int',[*args(3),{'type':'boolean','value':True},*args(30000)])
        entered('java',3);j('call.cancel',{'call_id':cooperative});done=jdone(cooperative)
        check('running_interruptible_java_finishes_cancelled',done['state']=='cancelled' and done['cancel_requested'] and done['resources_released'])
        check('interruptible_java_finally_executed',(gate('java','state',3)>>8)&255==1);jrelease(cooperative)
        rejects('released_java_call_rejected','STALE_CALL',lambda:jstate(cooperative))

        # The Java worker owns actual references even when the JS handles disappear.
        gate('native','reset',4)
        obj=j('construct',{'class_name':'java.lang.StringBuilder','argument_types':['java.lang.String'],'return_type':'void','arguments':[{'type':'java.lang.String','value':'kept-after-release'}]})['value']['handle']
        held=jsubmit('holdObject',['int','java.lang.Object','int'],'java.lang.String',[*args(4),{'handle':obj},*args(30000)])
        entered('native',4);j('release',{'handles':[obj]});control.exports_sync.gc()
        check('running_call_owns_object_after_handle_release',not j('handles')['items'] and jstate(held)['state']=='running')
        gate('native','release',4);done=jdone(held)
        check('retained_object_used_after_gc',done['result']['value']['value']=='kept-after-release');jrelease(held)
        gate('native','reset',5)
        failing=jsubmit('throwAfterRelease',['int','int'],'int',args(5,30000));entered('native',5);gate('native','release',5);done=jdone(failing)
        check('async_exception_is_unwrapped',done['state']=='failed' and done['error']['class_name']=='java.lang.IllegalArgumentException' and 'async-fixture-5' in done['error']['message'])
        check('exception_releases_work_resources',done['resources_released']);jrelease(failing)

        # Queue bounds and native cancellation, using the same resident executor.
        for id in range(11):gate('native','reset',id)
        native_calls=[nsubmit(id) for id in range(10)]
        for id in [0,1]:entered('native',id)
        check('native_queue_bound_is_two_plus_eight',sum(nstate(call)['state']=='running' for call in native_calls)==2 and sum(nstate(call)['state']=='queued' for call in native_calls)==8)
        before=summary();rejects('native_queue_overflow_rejected','CALL_QUEUE_FULL',lambda:nsubmit(10))
        check('rejected_native_submission_does_not_leak_pin',summary()['native_call_leases']==before['native_call_leases']==10)
        rpc('call.cancel',{'call_id':native_calls[2]});done=ndone(native_calls[2])
        check('queued_native_cancel_never_enters_function',done['state']=='cancelled' and done['started_ms']==0 and gate('native','state',2)==0)
        check('queued_native_cancel_releases_module_lease',summary()['native_call_leases']==9)
        rpc('call.cancel',{'call_id':native_calls[0]});done=nstate(native_calls[0])
        check('native_interrupt_does_not_fake_completion',done['state']=='running' and done['cancel_requested'] and not done['resources_released'])
        rejects('running_native_call_cannot_release','CALL_BUSY',lambda:nrelease(native_calls[0]))
        for call in native_calls[3:]:rpc('call.cancel',{'call_id':call})
        for id in [0,1]:gate('native','release',id)
        for id,call in enumerate(native_calls):
            done=ndone(call)
            check('native_call_terminal_'+str(id),done['state']==('succeeded' if id<2 else 'cancelled') and done['resources_released'])
            if id<2:check('native_result_'+str(id),done['value']==1000+id)
            nrelease(call)
        rejects('released_native_call_rejected','STALE_CALL',lambda:nstate(native_calls[0]));drained()

        # Completed results are bounded independently from running work.
        cached=[]
        for _ in range(32):
            call=j('submit',{'operation':'invoke','params':{'class_name':PACKAGE+'.Fixture','method':'javaValue','static':True,'argument_types':['int'],'return_type':'int','arguments':args(41)}})['call_id']
            jdone(call);cached.append(call)
        rejects('java_result_cache_bound_enforced','CALL_LIMIT',lambda:jsubmit('nativeState',['int'],'int',args(0)))
        check('java_result_cache_is_queryable',len(j('call.list')['calls'])==32 and summary()['process_outstanding']==0)
        for call in cached:jrelease(call)
        cached=[]
        for _ in range(32):
            call=rpc('call.submit',{'instance_id':original['instance_id'],'symbol':'fixture_add','return':'i32','arguments':nargs(20,22)})['call_id'];ndone(call);cached.append(call)
        rejects('native_result_cache_bound_enforced','CALL_LIMIT',lambda:nsubmit(0))
        check('completed_native_results_hold_no_module_leases',summary()['native_call_leases']==0 and len(rpc('call.list')['calls'])==32)
        for call in cached:nrelease(call)

        # PC disconnect changes neither a resident call's ownership nor its args/pin.
        for id in [6,7]:gate('native','reset',id)
        obj=j('construct',{'class_name':'java.lang.StringBuilder','argument_types':['java.lang.String'],'return_type':'void','arguments':[{'type':'java.lang.String','value':'survives-pc-disconnect'}]})['value']['handle']
        java_id=jsubmit('holdObject',['int','java.lang.Object','int'],'java.lang.String',[*args(6),{'handle':obj},*args(30000)])
        native_id=nsubmit(7);entered('native',6);entered('native',7)
        disconnect();until(saved,lambda x:x.get('controller')=='phone',timeout=10)
        connect();check('reconnect_keeps_resident_runtime',agent.exports_sync.status()['runtime_id']==runtime_id)
        check('running_java_survives_pc_disconnect',jstate(java_id)['state']=='running' and not jstate(java_id)['cancel_requested'])
        check('running_native_survives_pc_disconnect',nstate(native_id)['state']=='running' and not nstate(native_id)['cancel_requested'])
        check('object_handle_survives_inflight_disconnect',any(x['handle']==obj for x in j('handles')['items']))
        check('resident_call_keeps_module_pin_without_pc',summary()['native_call_leases']==1)
        gate('native','release',6);gate('native','release',7)
        check('java_result_recovered_after_reconnect',jdone(java_id)['result']['value']['value']=='survives-pc-disconnect')
        check('native_result_recovered_after_reconnect',ndone(native_id)['value']==1007)
        jrelease(java_id);nrelease(native_id);j('release',{'handles':[obj]});drained()

        # Legacy SDK reset must detach immediately while real work retains its own refs.
        gate('native','reset',30)
        with TargetSession(serial,pid,timeout=10) as legacy:
            call=legacy.submit_call({'kind':'java','params':invoke('nativeGate',['int','int'],'int',args(30,30000))})['call_id']
            entered('native',30)
            try:legacy.wait_call(call,timeout=.02)
            except JavaWaitTimeout:check('sdk_wait_timeout_does_not_cancel',legacy.call_status(call)['state']=='running')
            else:check('sdk_wait_timeout_does_not_cancel',False)
            legacy.reset();start=time.monotonic();detached=legacy.wait_call(call,timeout=.2)
            check('sdk_reset_returns_detached_without_waiting_body',detached['state']=='detached' and time.monotonic()-start<.2)
            check('reset_detached_body_still_owns_process_slot',summary()['process_outstanding']==1)
            gate('native','release',30);drained();legacy.release_call(call)
            check('sdk_works_after_detached_completion',legacy.call_java(PACKAGE+'.Fixture','nativeAdd',['int','int'],'int',args(20,22),static=True)['value']['value']==42)

        # A separately loaded copy must be kept alive solely by the executing call.
        client=EngineClient(serial,pid,timeout=10);clients.append(client)
        baseline=client.call('module.instances',{'name':'libengine_fixture.so'})['instances']
        loaded=client.call('module.load',{'path':original['path']})['module']
        copied=next(m for m in client.call('module.instances',{'name':'libengine_fixture.so'})['instances'] if m['instance_id'] not in {x['instance_id'] for x in baseline})
        binding=client.call('module.bind',{'instance_id':copied['instance_id']})
        control.exports_sync.copyconfigure(copied);control.exports_sync.copygate('reset',24)
        call=client.call('call.submit',{'binding':binding['binding'],'symbol':'fixture_gate_wait','return':'i32','arguments':nargs(24,30000)})['call_id']
        until(lambda:control.exports_sync.copygate('state',24),lambda x:x&255==1)
        client.call('module.release',{'binding':binding['binding']});client.call('module.unload',{'module':loaded})
        check('async_lease_keeps_copy_after_original_refs_release',any(m['instance_id']==copied['instance_id'] for m in client.call('module.instances',{'name':'libengine_fixture.so'})['instances']))
        client.close();clients.remove(client)
        until(summary,lambda x:x['native_call_leases']==1)
        with EngineClient(serial,pid) as reconnect:
            rejects('connection_owned_call_not_reused_by_new_connection','STALE_CALL',lambda:reconnect.call('call.status',{'call_id':call}))
        check('disconnect_does_not_drop_running_copy_lease',summary()['process_outstanding']==1 and control.exports_sync.copygate('state',24)&255==1)
        control.exports_sync.copygate('release',24);drained()
        until(lambda:rpc('modules',{'name':'libengine_fixture.so'})['instances'],lambda rows:all(m['instance_id']!=copied['instance_id'] for m in rows))
        check('copy_unmaps_only_after_actual_return',True);evidence['leased_copy']=copied

        # Detached native work counts towards the process bound across connections.
        for id in range(8,24):gate('native','reset',id)
        for pair in range(7):
            client=EngineClient(serial,pid,timeout=10);clients.append(client)
            binding=client.call('module.bind',{'instance_id':original['instance_id']})
            for id in [8+pair*2,9+pair*2]:
                client.call('call.submit',{'binding':binding['binding'],'symbol':'fixture_gate_wait','return':'i32','arguments':nargs(id,30000)});entered('native',id)
            client.close();clients.remove(client)
            until(summary,lambda x:x['process_outstanding']==(pair+1)*2)
        check('detached_work_still_counts_against_process_limit',summary()['native_call_leases']==summary()['process_outstanding']==14)
        resident=[jsubmit('nativeGate',['int','int'],'int',args(id,30000)) for id in [22,23]]
        for id in [22,23]:entered('native',id)
        check('process_limit_is_sixteen_real_calls',summary()['process_outstanding']==16)
        rejects('process_limit_blocks_new_java_calls','PROCESS_CALL_LIMIT',lambda:jsubmit('nativeState',['int'],'int',args(0)))
        rejects('process_limit_blocks_new_native_calls','PROCESS_CALL_LIMIT',lambda:nsubmit(0))
        check('process_limit_rejection_does_not_leak_lease',summary()['native_call_leases']==14 and summary()['process_outstanding']==16)
        for id in range(8,24):gate('native','release',id)
        for call in resident:jdone(call);jrelease(call)
        final=drained();check('all_orphaned_work_and_module_leases_released',final['process_outstanding']==final['native_call_leases']==0)
        check('no_retained_native_or_java_call_records',not rpc('call.list')['calls'] and not j('call.list')['calls'])
        check('no_retained_object_handles',j('describe')['handles']==0)
        baseline=j('invoke',{'class_name':PACKAGE+'.Fixture','method':'nativeAdd','static':True,'argument_types':['int','int'],'return_type':'int','arguments':args(20,22)})
        check('original_target_behavior_preserved',baseline['value']['value']==42)
        check('no_resident_runtime_error',agent.exports_sync.status()['error'] is None)
        evidence['final_executor']=final
        result['passed']=all(checks.values())
    except Exception as error:
        result.update(error=str(error),traceback=traceback.format_exc())
    finally:
        for client in clients:
            try:client.close()
            except Exception:pass
        if control is not None:
            for kind in ['java','native']:
                for id in range(32):
                    try:gate(kind,'release',id)
                    except Exception:pass
            try:control.exports_sync.copygate('release',24)
            except Exception:pass
            try:drained()
            except Exception as error:result['cleanup_error']=str(error);result['passed']=False
            try:control.exports_sync.stop();control.unload()
            except Exception:pass
        if agent is not None:
            try:agent.exports_sync.relinquish();agent.unload()
            except Exception:pass
        if session is not None:
            try:session.detach()
            except Exception:pass
        if port is not None:adb('forward','--remove','tcp:'+str(port))
        if profile_backup is None:adb('shell','run-as',HOST,'rm','-f',BASE+'nativeengine-resident.json')
        else:subprocess.run(['adb','-s',serial,'shell','run-as',HOST,'sh','-c','"cat > '+BASE+'nativeengine-resident.json"'],input=profile_backup,capture_output=True,check=True)
    result['scope']='Only bounded self-built Java/native gates and standard-library objects; no hard cancellation or crash isolation claimed.'
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--serial',required=True);parser.add_argument('--output',type=Path,required=True);args=parser.parse_args()
    args.output.parent.mkdir(parents=True,exist_ok=True)
    try:result=verify(args.serial,args.output)
    except Exception as error:result={'passed':False,'error':str(error),'traceback':traceback.format_exc()}
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k!='evidence'},ensure_ascii=True,indent=2))
    if not result['passed']:raise SystemExit(1)
