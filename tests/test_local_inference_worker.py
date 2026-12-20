import tempfile, unittest
from pathlib import Path
from core.device_pairing import DevicePairingService
from core.inference_jobs import InferenceJobService
from providers.ollama import OllamaProvider
from automation.local_inference_worker import LocalInferenceWorker
from core.authorization import AuthorizationDecision, Principal
from core.authorization_gateway import AuthorizationGateway

class FakeOllamaProvider(OllamaProvider):
 def __init__(self):
  super().__init__(model="test-model",timeout=45)
  self.available=True; self.response={"text":"local answer"}; self.error=None; self.calls=[]
 def is_available(self,**kwargs): return self.available
 def generate_chat(self,**kwargs):
  self.calls.append(kwargs)
  if self.error: raise self.error
  return self.response

class LocalWorkerTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup); root=Path(self.tmp.name)
  pair=DevicePairingService(root/"yuki.sqlite"); challenge=pair.create_pairing_challenge("owner"); self.device=pair.pair_device(challenge.code,"worker")
  self.jobs=InferenceJobService(root/"yuki.sqlite",pair); self.provider=FakeOllamaProvider()
  class Policy:
   def __init__(inner): inner.requests=[]; inner.allowed=True
   def authorize(inner,request):
    inner.requests.append(request)
    return AuthorizationDecision(inner.allowed,"decision","policy-v1","allowed" if inner.allowed else "denied")
  self.policy=Policy(); self.audit_events=[]
  self.gateway=AuthorizationGateway(self.policy,audit=lambda request,decision:self.audit_events.append((request.action,decision.allowed)))
  self.worker=self.make_worker()
 def make_worker(self, **kwargs):
  providers=kwargs.pop("providers",{"local/model":self.provider})
  return LocalInferenceWorker(
   self.jobs,self.device.token,providers,
   authorization_gateway=kwargs.pop("authorization_gateway",self.gateway),
   principal_for_device=kwargs.pop("principal_for_device",lambda device: Principal(
    device.device_id,"workload",tenant_id=device.owner_id,agent_id="inference-worker",
    permissions=frozenset({"inference:claim","inference:execute","inference:complete"}),
   )),
   policy_revision=kwargs.pop("policy_revision","policy-v1"),
   **kwargs,
  )
 def submit(self,model="local/model",text="hello"):
  return self.jobs.create_job("owner",model_id=model,device_id=self.device.device.device_id,input_text=text)
 def test_idle_without_jobs(self):
  result=self.worker.run_once(); self.assertEqual(result.status,"idle"); self.assertFalse(result.claimed)
 def test_runs_allowlisted_model(self):
  job=self.submit(); result=self.worker.run_once()
  self.assertEqual(result.status,"succeeded"); self.assertEqual(self.jobs.get_job("owner",job.job_id).result_text,"local answer")
  self.assertEqual(len(self.provider.calls),1)
  self.assertEqual(self.provider.calls[0]["messages"],[{"role":"user","content":"hello"}])
  self.assertEqual(self.provider.calls[0]["tools"],[])
  self.assertEqual(self.provider.calls[0]["tool_choice"],"none")
  self.assertIsInstance(self.provider.calls[0]["deadline_monotonic"],float)
 def test_unlisted_model_fails_without_provider_call(self):
  job=self.submit("untrusted/model"); result=self.worker.run_once()
  self.assertEqual(result.error_code,"model_not_allowlisted"); self.assertEqual(self.provider.calls,[])
  self.assertEqual(self.jobs.get_job("owner",job.job_id).error_code,"model_not_allowlisted")
 def test_unavailable_model_fails_closed(self):
  job=self.submit(); self.provider.available=False
  self.assertEqual(self.worker.run_once().error_code,"model_unavailable"); self.assertEqual(self.provider.calls,[])
 def test_provider_error_is_sanitized(self):
  job=self.submit(); self.provider.error=RuntimeError("secret endpoint and prompt")
  result=self.worker.run_once(); self.assertEqual(result.error_code,"inference_failed")
  self.assertEqual(self.jobs.get_job("owner",job.job_id).error_code,"inference_failed")
 def test_output_is_bounded(self):
  job=self.submit(); worker=self.make_worker(max_output_bytes=3)
  self.provider.response={"text":"too long"}
  self.assertEqual(worker.run_once().error_code,"output_too_large")
  self.assertEqual(self.jobs.get_job("owner",job.job_id).status,"failed")
 def test_execution_deadline_must_fit_inside_job_lease(self):
  with self.assertRaisesRegex(ValueError,"execution_timeout_must_fit_inside_job_lease"):
   self.make_worker(execution_timeout=self.jobs.lease_seconds - 4)

 def test_slow_model_availability_cannot_start_generation_after_deadline(self):
  job=self.submit(); clock=[10.0]
  def slow_availability(**kwargs):
   self.assertGreater(kwargs["deadline_monotonic"],clock[0])
   clock[0]=kwargs["deadline_monotonic"] + 0.01
   return True
  self.provider.is_available=slow_availability
  worker=self.make_worker(monotonic_clock=lambda:clock[0],execution_timeout=2)
  result=worker.run_once()
  self.assertEqual(result.error_code,"inference_deadline_exceeded")
  self.assertEqual(self.provider.calls,[])
  persisted=self.jobs.get_job("owner",job.job_id)
  self.assertEqual(persisted.status,"failed")
  self.assertIsNone(persisted.result_text)
  self.assertEqual(persisted.error_code,"inference_deadline_exceeded")

 def test_late_provider_result_is_rejected_after_monotonic_deadline(self):
  job=self.submit(); clock=[10.0]
  original=self.provider.generate_chat
  def slow_generate(**kwargs):
   self.assertGreater(kwargs["deadline_monotonic"],clock[0])
   clock[0]=kwargs["deadline_monotonic"] + 0.01
   return original(**kwargs)
  self.provider.generate_chat=slow_generate
  worker=self.make_worker(monotonic_clock=lambda:clock[0],execution_timeout=2)
  result=worker.run_once()
  self.assertEqual(result.error_code,"inference_deadline_exceeded")
  stored=self.jobs.get_job("owner",job.job_id)
  self.assertEqual(stored.status,"failed")
  self.assertIsNone(stored.result_text)
  self.assertEqual(stored.error_code,"inference_deadline_exceeded")

 def test_long_inference_renews_exact_claim_and_completes(self):
  import time
  renewals=[]
  original_renew=self.jobs.renew_job_lease
  def renew(device_token,job_id,*,lease_token):
   renewals.append((job_id,lease_token))
   return original_renew(device_token,job_id,lease_token=lease_token)
  self.jobs.renew_job_lease=renew
  original_generate=self.provider.generate_chat
  def slow_generate(**kwargs):
   time.sleep(0.12)
   return original_generate(**kwargs)
  self.provider.generate_chat=slow_generate
  job=self.submit()
  worker=self.make_worker(heartbeat_interval=0.02)
  result=worker.run_once()
  self.assertEqual(result.status,"succeeded")
  self.assertGreaterEqual(len(renewals),1)
  self.assertTrue(all(item[0]==job.job_id and item[1] for item in renewals))
  self.assertEqual(self.jobs.get_job("owner",job.job_id).result_text,"local answer")

 def test_long_reserved_inference_renews_resource_lease_with_job_claim(self):
  import time
  from core.device_resource_reservations import DeviceResourceReservationService
  root=Path(self.tmp.name)
  reservations=DeviceResourceReservationService(
   root/"reservations.sqlite", lease_seconds=5,
   pairing_service=self.jobs.pairing,
  )
  reservations.publish_capacity(
   "owner", self.device.device.device_id,
   memory_bytes=1024*1024, cpu_millicores=2000,
  )
  self.jobs=InferenceJobService(
   self.jobs.database_path, self.jobs.pairing,
   lease_seconds=30, reservation_service=reservations,
  )
  job=self.jobs.create_reserved_job(
   "owner", model_id="local/model", device_id=self.device.device.device_id,
   input_text="reserved inference", memory_bytes=1024, cpu_millicores=250,
   idempotency_key="worker-reservation-heartbeat",
  )
  reservation=reservations.get_reservation_by_idempotency_key(
   "owner", "worker-reservation-heartbeat",
  )
  self.assertIsNotNone(reservation)
  before=reservation["expires_at"]
  original_generate=self.provider.generate_chat
  def slow_generate(**kwargs):
   time.sleep(0.16)
   return original_generate(**kwargs)
  self.provider.generate_chat=slow_generate
  # Keep the 30-second job lease above provider timeout plus the required
  # 15-second safety margin while the shorter reservation lease is renewed.
  self.provider.timeout=1
  worker=self.make_worker(heartbeat_interval=0.02, execution_timeout=10)
  result=worker.run_once()
  self.assertEqual(result.status,"succeeded")
  after=reservations.get_reservation_by_id(
   "owner", reservation["reservation_id"],
  )
  self.assertGreater(after["expires_at"],before)
  self.assertEqual(after["status"],"released")
  self.assertEqual(self.jobs.get_job("owner",job.job_id).result_text,"local answer")

 def test_renewal_failure_discards_late_provider_output(self):
  import time
  job=self.submit()
  def slow_generate(**kwargs):
   time.sleep(0.08)
   return {"text":"must not publish"}
  self.provider.generate_chat=slow_generate
  self.jobs.renew_job_lease=lambda *args,**kwargs:False
  worker=self.make_worker(heartbeat_interval=0.01)
  result=worker.run_once()
  self.assertEqual(result.error_code,"inference_lease_lost")
  persisted=self.jobs.get_job("owner",job.job_id)
  self.assertEqual(persisted.status,"running")
  self.assertIsNone(persisted.result_text)

 def test_shutdown_during_generation_discards_output(self):
  import threading
  entered=threading.Event(); release=threading.Event()
  job=self.submit()
  def blocked_generate(**kwargs):
   entered.set(); release.wait(2)
   return {"text":"must not publish"}
  self.provider.generate_chat=blocked_generate
  worker=self.make_worker(heartbeat_interval=0.01)
  results=[]
  runner=threading.Thread(target=lambda:results.append(worker.run_once()))
  runner.start()
  self.assertTrue(entered.wait(1))
  worker.shutdown()
  release.set()
  runner.join(2)
  self.assertFalse(runner.is_alive())
  self.assertEqual(results[0].error_code,"inference_lease_lost")
  self.assertIsNone(self.jobs.get_job("owner",job.job_id).result_text)

 def test_renewal_exception_discards_late_provider_output(self):
  import time
  job=self.submit()
  def slow_generate(**kwargs):
   time.sleep(0.08)
   return {"text":"must not publish"}
  self.provider.generate_chat=slow_generate
  def fail_renewal(*args,**kwargs):
   raise RuntimeError("private database detail")
  self.jobs.renew_job_lease=fail_renewal
  worker=self.make_worker(heartbeat_interval=0.01)
  result=worker.run_once()
  self.assertEqual(result.error_code,"inference_lease_lost")
  persisted=self.jobs.get_job("owner",job.job_id)
  self.assertIsNone(persisted.result_text)

 def test_concurrent_run_once_does_not_claim_second_job(self):
  import threading
  entered=threading.Event(); release=threading.Event()
  first=self.submit(text="first")
  second=self.submit(text="second")
  def blocked_generate(**kwargs):
   entered.set(); release.wait(2)
   return {"text":"first answer"}
  self.provider.generate_chat=blocked_generate
  worker=self.make_worker(heartbeat_interval=0.01)
  results=[]
  runner=threading.Thread(target=lambda:results.append(worker.run_once()))
  runner.start()
  self.assertTrue(entered.wait(1))
  concurrent=worker.run_once()
  self.assertEqual(concurrent.status,"busy")
  self.assertEqual(self.jobs.get_job("owner",second.job_id).status,"queued")
  release.set(); runner.join(2)
  self.assertFalse(runner.is_alive())
  self.assertEqual(results[0].status,"succeeded")
  self.assertEqual(self.jobs.get_job("owner",first.job_id).result_text,"first answer")

 def test_shutdown_at_completion_authorization_prevents_publication(self):
  job=self.submit()
  worker=self.make_worker()
  original=self.policy.authorize
  def shutdown_before_publish(request):
   if request.action=="inference:complete":
    worker.shutdown()
   return original(request)
  self.policy.authorize=shutdown_before_publish
  result=worker.run_once()
  self.assertEqual(result.error_code,"inference_lease_lost")
  persisted=self.jobs.get_job("owner",job.job_id)
  self.assertEqual(persisted.status,"running")
  self.assertIsNone(persisted.result_text)

 def test_shutdown_racing_with_claim_never_starts_provider(self):
  job=self.submit()
  worker=self.make_worker()
  original_claim=self.jobs.claim_next
  def claim_then_shutdown(token):
   claimed=original_claim(token)
   worker.shutdown()
   return claimed
  self.jobs.claim_next=claim_then_shutdown
  result=worker.run_once()
  self.assertEqual(result.error_code,"inference_worker_shutdown")
  self.assertEqual(self.provider.calls,[])
  persisted=self.jobs.get_job("owner",job.job_id)
  self.assertEqual(persisted.status,"running")
  self.assertIsNone(persisted.result_text)

 def test_shutdown_before_run_does_not_claim_queued_job(self):
  job=self.submit()
  worker=self.make_worker()
  worker.shutdown()
  result=worker.run_once()
  self.assertEqual(result.status,"shutdown")
  self.assertEqual(self.jobs.get_job("owner",job.job_id).status,"queued")
  self.assertEqual(self.provider.calls,[])

 def test_heartbeat_interval_is_bounded(self):
  with self.assertRaisesRegex(ValueError,"heartbeat_interval_must_be_positive_and_below_half_lease"):
   self.make_worker(heartbeat_interval=self.jobs.lease_seconds/2)

 def test_lease_must_outlast_provider_timeout(self):
  class SlowProvider(FakeOllamaProvider):
   def __init__(self): super().__init__(); self.timeout=120
  with self.assertRaisesRegex(ValueError,"job_lease_must_exceed_provider_timeout_by_15_seconds"):
   self.make_worker(providers={"local/model":SlowProvider()})
 def test_provider_mapping_validated(self):
  with self.assertRaises(ValueError): self.make_worker(providers={})
  with self.assertRaises(TypeError): self.make_worker(providers={"m":object()})
 def test_revocation_during_generation_prevents_completion(self):
  job=self.submit()
  original=self.provider.generate_chat
  def revoke_then_generate(**kwargs):
   self.jobs.pairing.revoke_device("owner",self.device.device.device_id)
   return original(**kwargs)
  self.provider.generate_chat=revoke_then_generate
  with self.assertRaises(PermissionError):
   self.worker.run_once()
  persisted=self.jobs.get_job("owner",job.job_id)
  self.assertEqual(persisted.status,"cancelled")
  self.assertIsNone(persisted.result_text)

 def test_claim_and_provider_invocation_are_authorized_and_audited(self):
  job=self.submit(); result=self.worker.run_once()
  self.assertEqual(result.status,"succeeded")
  self.assertEqual([r.action for r in self.policy.requests],["inference:claim","inference:execute","inference:complete"])
  self.assertEqual(self.policy.requests[-1].task_id,job.job_id)
  self.assertTrue(self.policy.requests[-2].resource.startswith("inference-request:sha256:"))
  self.assertNotIn("hello",self.policy.requests[-1].resource)
  self.assertEqual(len(self.audit_events),3)
 def test_stale_policy_revision_denies_claim_before_consumption(self):
  job=self.submit()
  worker=self.make_worker(policy_revision="stale-policy")
  with self.assertRaises(PermissionError): worker.run_once()
  self.assertEqual(self.jobs.get_job("owner",job.job_id).status,"queued")
  self.assertEqual(self.provider.calls,[])
 def test_claim_denial_prevents_job_consumption(self):
  job=self.submit(); self.policy.allowed=False
  with self.assertRaises(PermissionError): self.worker.run_once()
  self.assertEqual(self.jobs.get_job("owner",job.job_id).status,"queued")
  self.assertEqual(self.provider.calls,[])
 def test_execution_denial_prevents_provider_call_and_fails_job(self):
  job=self.submit()
  original=self.policy.authorize
  def deny_execution(request):
   if request.action=="inference:execute":
    return AuthorizationDecision(False,"decision","policy-v1","denied")
   return original(request)
  self.policy.authorize=deny_execution
  result=self.worker.run_once()
  self.assertEqual(result.error_code,"inference_not_authorized")
  self.assertEqual(self.provider.calls,[])
  self.assertEqual(self.jobs.get_job("owner",job.job_id).error_code,"inference_not_authorized")

 def test_completion_denial_prevents_result_persistence(self):
  job=self.submit()
  original=self.policy.authorize
  def deny_completion(request):
   if request.action=="inference:complete":
    return AuthorizationDecision(False,"decision","policy-v1","denied")
   return original(request)
  self.policy.authorize=deny_completion
  with self.assertRaises(PermissionError):
   self.worker.run_once()
  persisted=self.jobs.get_job("owner",job.job_id)
  self.assertEqual(persisted.status,"running")
  self.assertIsNone(persisted.result_text)
  self.assertEqual(len(self.provider.calls),1)

 def test_audit_failure_blocks_claim_and_provider_execution(self):
  job=self.submit()
  worker=self.make_worker(authorization_gateway=AuthorizationGateway(self.policy,audit=lambda *_:False))
  with self.assertRaises(PermissionError): worker.run_once()
  self.assertEqual(self.jobs.get_job("owner",job.job_id).status,"queued")
  self.assertEqual(self.provider.calls,[])
 def test_invalid_device_principal_cannot_claim_jobs(self):
  job=self.submit()
  worker=self.make_worker(principal_for_device=lambda device: Principal("wrong-device","workload",tenant_id="owner",agent_id="worker"))
  with self.assertRaises(PermissionError): worker.run_once()
  self.assertEqual(self.jobs.get_job("owner",job.job_id).status,"queued")
 def test_authorization_dependencies_are_mandatory(self):
  with self.assertRaises(TypeError): LocalInferenceWorker(self.jobs,self.device.token,{"local/model":self.provider})

if __name__=="__main__": unittest.main()
