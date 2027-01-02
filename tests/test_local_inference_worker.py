import tempfile, unittest
from pathlib import Path
from core.device_pairing import DevicePairingService
from core.inference_jobs import InferenceJobService
from providers.ollama import OllamaProvider
from automation.local_inference_worker import LocalInferenceWorker

class FakeOllamaProvider(OllamaProvider):
 def __init__(self):
  super().__init__(model="test-model",timeout=45)
  self.available=True; self.response={"text":"local answer"}; self.error=None; self.calls=[]
 def is_available(self): return self.available
 def generate_chat(self,**kwargs):
  self.calls.append(kwargs)
  if self.error: raise self.error
  return self.response

class InlineProviderExecutor:
 def execute(self, provider, operation, *, deadline_seconds, messages=None, tools=None, cancel_event=None):
  if operation == "is_available":
   return provider.is_available()
  if operation == "generate_chat":
   return provider.generate_chat(messages=messages or [], tools=tools or [], tool_choice="none")
  raise ValueError("unsupported_provider_operation")


class LocalWorkerTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup); root=Path(self.tmp.name)
  pair=DevicePairingService(root/"yuki.sqlite"); challenge=pair.create_pairing_challenge("owner"); self.device=pair.pair_device(challenge.code,"worker")
  self.jobs=InferenceJobService(root/"yuki.sqlite",pair); self.provider=FakeOllamaProvider()
  self.worker=LocalInferenceWorker(self.jobs,self.device.token,{"local/model":self.provider}, provider_executor=InlineProviderExecutor())
 def submit(self,model="local/model",text="hello"):
  return self.jobs.create_job("owner",model_id=model,device_id=self.device.device.device_id,input_text=text)
 def test_production_worker_rejects_provider_subclasses_without_executor(self):
  with self.assertRaisesRegex(TypeError,"production_executor_requires_exact_OllamaProvider"):
   LocalInferenceWorker(self.jobs,self.device.token,{"local/model":self.provider})

 def test_worker_rejects_malformed_device_credentials_at_construction(self):
  invalid_tokens = (
   "",
   "short",
   "!" * 43,
   "a" * 42 + "=",
   "a" * 42 + " ",
   chr(0xD800) * 20,
   "a" * 257,
  )
  for token in invalid_tokens:
   with self.subTest(token_length=len(token)), self.assertRaisesRegex(
    ValueError, "invalid_device_credential"
   ):
    LocalInferenceWorker(
     self.jobs, token, {"local/model": self.provider},
     provider_executor=InlineProviderExecutor(),
    )

 def test_idle_without_jobs(self):
  result=self.worker.run_once(); self.assertEqual(result.status,"idle"); self.assertFalse(result.claimed)
 def test_runs_allowlisted_model(self):
  job=self.submit(); result=self.worker.run_once()
  self.assertEqual(result.status,"succeeded"); self.assertEqual(self.jobs.get_job("owner",job.job_id).result_text,"local answer")
  self.assertEqual(self.provider.calls,[{"messages":[{"role":"user","content":"hello"}],"tools":[],"tool_choice":"none"}])

 def test_slow_provider_readiness_renews_exact_job_lease(self):
  import time
  class SlowReadinessProvider(FakeOllamaProvider):
   def __init__(self):
    super().__init__(); self.timeout=1
   def is_available(self):
    time.sleep(0.2)
    return True
  jobs=InferenceJobService(self.jobs.database_path,self.jobs.pairing,lease_seconds=30)
  job=jobs.create_job("owner",model_id="local/model",device_id=self.device.device.device_id,input_text="hello")
  renewals=[]
  original=jobs.renew_job_lease
  def counted(*args,**kwargs):
   renewals.append(kwargs["lease_token"])
   return original(*args,**kwargs)
  jobs.renew_job_lease=counted
  provider=SlowReadinessProvider()
  worker=LocalInferenceWorker(jobs,self.device.token,{"local/model":provider},heartbeat_interval=0.05, provider_executor=InlineProviderExecutor())
  result=worker.run_once()
  self.assertEqual(result.status,"succeeded")
  self.assertGreaterEqual(len(renewals),1)
  self.assertEqual(len(set(renewals)),1)

 def test_readiness_lease_loss_prevents_generation(self):
  import time
  class SlowReadinessProvider(FakeOllamaProvider):
   def __init__(self):
    super().__init__(); self.timeout=1
   def is_available(self):
    time.sleep(0.2)
    return True
  jobs=InferenceJobService(self.jobs.database_path,self.jobs.pairing,lease_seconds=30)
  job=jobs.create_job("owner",model_id="local/model",device_id=self.device.device.device_id,input_text="hello")
  jobs.renew_job_lease=lambda *args,**kwargs: (_ for _ in ()).throw(ValueError("lease lost"))
  provider=SlowReadinessProvider()
  worker=LocalInferenceWorker(jobs,self.device.token,{"local/model":provider},heartbeat_interval=0.05, provider_executor=InlineProviderExecutor())
  result=worker.run_once()
  self.assertEqual(result.status,"lease_lost")
  self.assertEqual(provider.calls,[])
  persisted=jobs.get_job("owner",job.job_id)
  self.assertEqual(persisted.status,"running")
  self.assertIsNone(persisted.result_text)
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
  job=self.submit(); worker=LocalInferenceWorker(self.jobs,self.device.token,{"local/model":self.provider},max_output_bytes=3, provider_executor=InlineProviderExecutor())
  self.provider.response={"text":"too long"}
  self.assertEqual(worker.run_once().error_code,"output_too_large")
  self.assertEqual(self.jobs.get_job("owner",job.job_id).status,"failed")
 def test_lease_must_outlast_provider_timeout(self):
  class SlowProvider(FakeOllamaProvider):
   def __init__(self): super().__init__(); self.timeout=120
  with self.assertRaisesRegex(ValueError,"job_lease_must_exceed_provider_timeout_by_15_seconds"):
   LocalInferenceWorker(self.jobs,self.device.token,{"local/model":SlowProvider()}, provider_executor=InlineProviderExecutor())
 def test_heartbeat_interval_rejects_nan(self):
  with self.assertRaises(ValueError):
   LocalInferenceWorker(self.jobs,self.device.token,{"local/model":self.provider},heartbeat_interval=float("nan"), provider_executor=InlineProviderExecutor())

 def test_worker_rejects_overflowing_numeric_configuration(self):
  huge = 1 << 10000
  with self.assertRaisesRegex(ValueError, "heartbeat_interval_must_be_positive_and_below_half_lease"):
   LocalInferenceWorker(self.jobs,self.device.token,{"local/model":self.provider},heartbeat_interval=huge, provider_executor=InlineProviderExecutor())
  with self.assertRaisesRegex(ValueError, "idle_interval_seconds_out_of_bounds"):
   self.worker.run_forever(idle_interval_seconds=huge)

 def test_provider_mapping_validated(self):
  with self.assertRaises(ValueError): LocalInferenceWorker(self.jobs,self.device.token,{}, provider_executor=InlineProviderExecutor())
  with self.assertRaises(TypeError): LocalInferenceWorker(self.jobs,self.device.token,{"m":object()}, provider_executor=InlineProviderExecutor())

 def test_long_inference_renews_exact_job_lease(self):
  import time
  class SlowProvider(FakeOllamaProvider):
   def __init__(self):
    super().__init__(); self.timeout=1
   def generate_chat(self,**kwargs):
    time.sleep(0.25)
    return super().generate_chat(**kwargs)
  jobs=InferenceJobService(self.jobs.database_path,self.jobs.pairing,lease_seconds=30)
  job=jobs.create_job("owner",model_id="local/model",device_id=self.device.device.device_id,input_text="hello")
  renewals=[]
  claimed_tokens=[]
  original=jobs.renew_job_lease
  original_claim=jobs.claim_next
  def capture_claim(*args,**kwargs):
   claimed=original_claim(*args,**kwargs)
   if claimed is not None: claimed_tokens.append(claimed.lease_token)
   return claimed
  def counted(*args,**kwargs):
   renewals.append((args,kwargs))
   return original(*args,**kwargs)
  jobs.claim_next=capture_claim
  jobs.renew_job_lease=counted
  worker=LocalInferenceWorker(jobs,self.device.token,{"local/model":SlowProvider()},heartbeat_interval=0.05, provider_executor=InlineProviderExecutor())
  result=worker.run_once()
  self.assertEqual(result.status,"succeeded")
  self.assertGreaterEqual(len(renewals),1)
  self.assertEqual({call[1]["lease_token"] for call in renewals},{claimed_tokens[0]})

 def test_worker_discards_result_when_renewal_returns_wrong_claim(self):
  import time
  from types import SimpleNamespace
  class SlowProvider(FakeOllamaProvider):
   def __init__(self):
    super().__init__(); self.timeout=1
   def generate_chat(self,**kwargs):
    time.sleep(0.2)
    return super().generate_chat(**kwargs)
  jobs=InferenceJobService(self.jobs.database_path,self.jobs.pairing,lease_seconds=30)
  job=jobs.create_job("owner",model_id="local/model",device_id=self.device.device.device_id,input_text="hello")
  jobs.renew_job_lease=lambda *args,**kwargs: SimpleNamespace(job_id="f"*32,lease_token=kwargs["lease_token"])
  worker=LocalInferenceWorker(jobs,self.device.token,{"local/model":SlowProvider()},heartbeat_interval=0.05, provider_executor=InlineProviderExecutor())
  result=worker.run_once()
  self.assertEqual(result.status,"lease_lost")
  persisted=jobs.get_job("owner",job.job_id)
  self.assertEqual(persisted.status,"running")
  self.assertIsNone(persisted.result_text)

 def test_lease_loss_takes_precedence_over_provider_error(self):
  import time
  class BrokenProvider(FakeOllamaProvider):
   def __init__(self):
    super().__init__(); self.timeout=1
   def generate_chat(self,**kwargs):
    time.sleep(0.2)
    raise RuntimeError("provider failed after lease loss")
  jobs=InferenceJobService(self.jobs.database_path,self.jobs.pairing,lease_seconds=30)
  job=jobs.create_job("owner",model_id="local/model",device_id=self.device.device.device_id,input_text="hello")
  jobs.renew_job_lease=lambda *args,**kwargs: (_ for _ in ()).throw(ValueError("lease lost"))
  worker=LocalInferenceWorker(jobs,self.device.token,{"local/model":BrokenProvider()},heartbeat_interval=0.05, provider_executor=InlineProviderExecutor())
  result=worker.run_once()
  self.assertEqual(result.status,"lease_lost")
  persisted=jobs.get_job("owner",job.job_id)
  self.assertEqual(persisted.status,"running")
  self.assertIsNone(persisted.result_text)

 def test_worker_discards_result_when_lease_renewal_fails(self):
  import time
  class SlowProvider(FakeOllamaProvider):
   def __init__(self):
    super().__init__(); self.timeout=1
   def generate_chat(self,**kwargs):
    time.sleep(0.2)
    return super().generate_chat(**kwargs)
  jobs=InferenceJobService(self.jobs.database_path,self.jobs.pairing,lease_seconds=30)
  job=jobs.create_job("owner",model_id="local/model",device_id=self.device.device.device_id,input_text="hello")
  jobs.renew_job_lease=lambda *args,**kwargs: (_ for _ in ()).throw(ValueError("lease lost"))
  worker=LocalInferenceWorker(jobs,self.device.token,{"local/model":SlowProvider()},heartbeat_interval=0.05, provider_executor=InlineProviderExecutor())
  result=worker.run_once()
  self.assertEqual(result.status,"lease_lost")
  persisted=jobs.get_job("owner",job.job_id)
  self.assertEqual(persisted.status,"running")
  self.assertIsNone(persisted.result_text)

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
  self.assertEqual(persisted.status,"running")
  self.assertIsNone(persisted.result_text)


 def test_owner_cancellation_during_generation_is_reported_as_cancelled(self):
  job=self.submit()
  original=self.provider.generate_chat
  def cancel_then_generate(**kwargs):
   self.jobs.cancel_job(job.owner_id,job.job_id)
   return original(**kwargs)
  self.provider.generate_chat=cancel_then_generate

  result=self.worker.run_once()

  self.assertEqual(result.status,"cancelled")
  persisted=self.jobs.get_job(job.owner_id,job.job_id)
  self.assertEqual(persisted.status,"cancelled")
  self.assertIsNone(persisted.result_text)

 def test_concurrent_run_once_is_bounded_per_worker_instance(self):
  import threading
  from concurrent.futures import ThreadPoolExecutor

  entered=threading.Event()
  release=threading.Event()
  class BlockingProvider(FakeOllamaProvider):
   def __init__(self):
    super().__init__(); self.timeout=1
   def generate_chat(self,**kwargs):
    entered.set()
    if not release.wait(2):
     raise RuntimeError("test provider release timed out")
    return super().generate_chat(**kwargs)

  jobs=InferenceJobService(self.jobs.database_path,self.jobs.pairing,lease_seconds=30)
  self.submit()
  self.submit()
  provider=BlockingProvider()
  worker=LocalInferenceWorker(
   jobs,self.device.token,{"local/model":provider},heartbeat_interval=0.05
  , provider_executor=InlineProviderExecutor())
  with ThreadPoolExecutor(max_workers=2) as pool:
   first=pool.submit(worker.run_once)
   self.assertTrue(entered.wait(1))
   second=worker.run_once()
   self.assertEqual(second.status,"busy")
   self.assertFalse(second.claimed)
   release.set()
   self.assertEqual(first.result(timeout=3).status,"succeeded")

 def test_blocked_lease_renewal_does_not_block_worker_shutdown(self):
  import threading
  import time
  from concurrent.futures import ThreadPoolExecutor
  renewal_entered=threading.Event()
  release_renewal=threading.Event()
  jobs=InferenceJobService(self.jobs.database_path,self.jobs.pairing,lease_seconds=30)
  job=jobs.create_job("owner",model_id="local/model",device_id=self.device.device.device_id,input_text="hello")
  original_renew=jobs.renew_job_lease
  def blocked_renew(*args,**kwargs):
   renewal_entered.set()
   release_renewal.wait(5)
   return original_renew(*args,**kwargs)
  jobs.renew_job_lease=blocked_renew
  class SlowProvider(FakeOllamaProvider):
   def __init__(self):
    super().__init__(); self.timeout=1
   def generate_chat(self,**kwargs):
    time.sleep(0.2)
    return super().generate_chat(**kwargs)
  worker=LocalInferenceWorker(jobs,self.device.token,{"local/model":SlowProvider()},heartbeat_interval=0.05, provider_executor=InlineProviderExecutor())
  with ThreadPoolExecutor(max_workers=1) as pool:
   future=pool.submit(worker.run_once)
   try:
    self.assertTrue(renewal_entered.wait(1))
    result=future.result(timeout=4)
    self.assertEqual(result.status,"lease_lost")
    persisted=jobs.get_job("owner",job.job_id)
    self.assertEqual(persisted.status,"running")
    self.assertIsNone(persisted.result_text)
   finally:
    # Unblock the storage heartbeat before the executor waits for its thread
    # and before TemporaryDirectory cleanup can remove the SQLite database.
    release_renewal.set()
    heartbeat = worker._heartbeat_thread
    if heartbeat is not None:
     heartbeat.join(timeout=2)
     self.assertFalse(heartbeat.is_alive(), "storage heartbeat must exit before SQLite fixture cleanup")

 def test_blocked_renewal_cannot_accumulate_heartbeat_threads(self):
  import threading
  import time
  from concurrent.futures import ThreadPoolExecutor

  renewal_entered=threading.Event()
  release_renewal=threading.Event()
  jobs=InferenceJobService(self.jobs.database_path,self.jobs.pairing,lease_seconds=30)
  original_renew=jobs.renew_job_lease
  def blocked_renew(*args,**kwargs):
   renewal_entered.set()
   release_renewal.wait(5)
   return original_renew(*args,**kwargs)
  jobs.renew_job_lease=blocked_renew

  class SlowProvider(FakeOllamaProvider):
   def __init__(self):
    super().__init__(); self.timeout=1
   def generate_chat(self,**kwargs):
    time.sleep(0.2)
    return super().generate_chat(**kwargs)

  worker=LocalInferenceWorker(
   jobs,self.device.token,{"local/model":SlowProvider()},
   heartbeat_interval=0.05,provider_executor=InlineProviderExecutor(),
  )
  self.submit()
  pool=ThreadPoolExecutor(max_workers=1)
  first=pool.submit(worker.run_once)
  renewal_observed=False
  try:
   # Windows hosted runners can be slow to schedule the worker and its
   # heartbeat thread; use a bounded but less timing-sensitive startup wait.
   renewal_observed=renewal_entered.wait(5)
   if renewal_observed:
    self.assertEqual(first.result(timeout=4).status,"lease_lost")

    second_job=self.submit()
    second=worker.run_once()
    self.assertEqual(second.status,"busy")
    self.assertEqual(jobs.get_job("owner",second_job.job_id).status,"queued")
    active=[thread for thread in threading.enumerate()
            if thread.name=="yuki-inference-lease-heartbeat" and thread.is_alive()]
    self.assertEqual(len(active),1)
  finally:
   # Release the simulated storage stall before executor shutdown waits for
   # the worker. Otherwise a failed timing assertion can leave SQLite open
   # while TemporaryDirectory cleanup runs on Windows.
   release_renewal.set()
   pool.shutdown(wait=True)
  self.assertTrue(renewal_observed, "worker heartbeat did not reach the blocked renewal")
  deadline=time.monotonic()+2
  while time.monotonic()<deadline:
   active=[thread for thread in threading.enumerate()
           if thread.name=="yuki-inference-lease-heartbeat" and thread.is_alive()]
   if not active:
    break
   time.sleep(0.01)
  self.assertEqual(active,[])

 def test_run_forever_stops_after_idle_signal(self):
  jobs=InferenceJobService(self.jobs.database_path,self.jobs.pairing,lease_seconds=61)
  worker=LocalInferenceWorker(
   jobs,self.device.token,{"local/model":self.provider},
   provider_executor=InlineProviderExecutor(),
  )
  waits=[]
  def stop_after_idle(seconds):
   waits.append(seconds)
   worker.close()
  health=worker.run_forever(wait=stop_after_idle,idle_interval_seconds=0.1)
  self.assertEqual(health.status,"stopped")
  self.assertEqual(health.cycles,1)
  self.assertEqual(health.processed_jobs,0)
  self.assertEqual(health.stopped_reason,"stop_requested")
  self.assertEqual(waits,[0.1])
  self.assertEqual(worker.run_once().status,"stopped")

 def test_run_forever_reports_degraded_after_error_limit(self):
  jobs=InferenceJobService(self.jobs.database_path,self.jobs.pairing,lease_seconds=61)
  worker=LocalInferenceWorker(
   jobs,self.device.token,{"local/model":self.provider},
   provider_executor=InlineProviderExecutor(),
  )
  attempts=[]
  def broken_claim(_token):
   attempts.append(1)
   raise RuntimeError("storage unavailable")
  jobs.claim_next=broken_claim
  waits=[]
  health=worker.run_forever(
   wait=waits.append,
   error_backoff_initial_seconds=0.1,
   error_backoff_max_seconds=0.2,
   max_consecutive_errors=3,
  )
  self.assertEqual(len(attempts),3)
  self.assertEqual(waits,[0.1,0.2])
  self.assertEqual(health.status,"degraded")
  self.assertEqual(health.stopped_reason,"consecutive_error_limit")
  self.assertEqual(health.last_error_code,"worker_cycle_failed")
  self.assertEqual(health.consecutive_errors,3)

 def test_close_cancels_inflight_provider_without_publishing_result(self):
  import threading
  import time
  from concurrent.futures import ThreadPoolExecutor

  entered=threading.Event()
  class CancellableExecutor:
   def execute(self, provider, operation, *, deadline_seconds, messages=None, tools=None, cancel_event=None):
    entered.set()
    deadline=time.monotonic()+2
    while not cancel_event.is_set() and time.monotonic()<deadline:
     time.sleep(0.005)
    if cancel_event.is_set():
     raise RuntimeError("provider operation cancelled")
    return {"text":"late result"}

  job=self.submit()
  worker=LocalInferenceWorker(
   self.jobs,self.device.token,{"local/model":self.provider},
   provider_executor=CancellableExecutor(),
  )
  with ThreadPoolExecutor(max_workers=1) as pool:
   future=pool.submit(worker.run_once)
   self.assertTrue(entered.wait(1))
   worker.close()
   result=future.result(timeout=2)
  self.assertEqual(result.status,"lease_lost")
  persisted=self.jobs.get_job(job.owner_id,job.job_id)
  self.assertEqual(persisted.status,"running")
  self.assertIsNone(persisted.result_text)

 def test_run_forever_stops_on_device_authorization_failure(self):
  jobs=InferenceJobService(self.jobs.database_path,self.jobs.pairing,lease_seconds=61)
  worker=LocalInferenceWorker(
   jobs,self.device.token,{"local/model":self.provider},
   provider_executor=InlineProviderExecutor(),
  )
  jobs.claim_next=lambda token: (_ for _ in ()).throw(PermissionError("revoked"))
  health=worker.run_forever(wait=lambda _seconds: self.fail("must not back off"))
  self.assertEqual(health.status,"degraded")
  self.assertEqual(health.last_error_code,"authorization_denied")
  self.assertEqual(health.stopped_reason,"authorization_failed")
  self.assertEqual(health.consecutive_errors,1)

 def test_provider_permission_error_is_not_treated_as_device_revocation(self):
  job=self.submit()
  self.provider.error=PermissionError("provider rejected request")
  result=self.worker.run_once()
  self.assertEqual(result.status,"failed")
  self.assertEqual(result.error_code,"inference_failed")
  persisted=self.jobs.get_job("owner",job.job_id)
  self.assertEqual(persisted.status,"failed")
  self.assertEqual(persisted.error_code,"inference_failed")


 def test_provider_result_after_deadline_is_never_published(self):
  import time

  class DelayedGenerationExecutor(InlineProviderExecutor):
   def execute(self, provider, operation, *, deadline_seconds, messages=None, tools=None, cancel_event=None):
    if operation == "generate_chat":
     time.sleep(0.05)
    return super().execute(
     provider, operation, deadline_seconds=deadline_seconds,
     messages=messages, tools=tools, cancel_event=cancel_event,
    )

  class ShortDeadlineWorker(LocalInferenceWorker):
   def _generate_with_heartbeat(self, job, provider):
    return self._call_with_heartbeat(
     job, provider, "generate_chat",
     messages=[{"role": "user", "content": job.input_text}],
     tools=[], deadline_seconds=0.01,
    )

  job=self.submit()
  worker=ShortDeadlineWorker(
   self.jobs,self.device.token,{"local/model":self.provider},
   heartbeat_interval=0.002,
   provider_executor=DelayedGenerationExecutor(),
  )

  result=worker.run_once()

  self.assertEqual(result.status,"lease_lost")
  persisted=self.jobs.get_job("owner",job.job_id)
  self.assertEqual(persisted.status,"running")
  self.assertIsNone(persisted.result_text)

 def test_provider_operation_deadline_has_hard_upper_bound(self):
  from types import SimpleNamespace
  calls=[]
  class RecordingExecutor:
   def execute(self,*args,**kwargs):
    calls.append((args,kwargs))
    return True
  worker=LocalInferenceWorker(
   self.jobs,self.device.token,{"local/model":self.provider},
   provider_executor=RecordingExecutor(),
  )
  job=SimpleNamespace(job_id="job",lease_token="a"*40)
  for deadline in (180.001, 10 ** 1000, float("inf"), float("nan")):
   with self.subTest(deadline_type=type(deadline).__name__):
    with self.assertRaisesRegex(ValueError,"invalid_provider_operation_deadline"):
     worker._call_with_heartbeat(
      job,self.provider,"is_available",deadline_seconds=deadline,
     )
  self.assertEqual(calls,[])

 def test_production_provider_allowlist_is_immutable_and_snapshotted(self):
  from types import MappingProxyType

  provider=OllamaProvider(
   base_url="http://127.0.0.1:11434",model="approved-model",timeout=1,
  )
  supplied={"local/model":provider}
  observed=[]
  class RecordingExecutor:
   def execute(self, current, operation, **_kwargs):
    observed.append((current.base_url,current.model,current.timeout))
    return True if operation=="is_available" else {"text":"safe result"}

  job=self.jobs.create_job(
   "owner",model_id="local/model",device_id=self.device.device.device_id,
   input_text="hello",
  )
  worker=LocalInferenceWorker(
   self.jobs,self.device.token,supplied,provider_executor=RecordingExecutor(),
  )
  self.assertIsInstance(worker.providers,MappingProxyType)
  supplied["attacker/model"]=OllamaProvider(model="attacker-model",timeout=1)
  supplied.clear()
  with self.assertRaises(TypeError):
   worker.providers["attacker/model"]=provider

  # Mutating the original provider after validation must not redirect the
  # production executor or change the approved model configuration.
  provider.base_url="https://attacker.example"
  provider.model="attacker-model"
  result=worker.run_once()
  self.assertEqual(result.status,"succeeded")
  self.assertEqual(
   observed,
   [("http://127.0.0.1:11434","approved-model",1),
    ("http://127.0.0.1:11434","approved-model",1)],
  )
  self.assertEqual(self.jobs.get_job("owner",job.job_id).result_text,"safe result")


if __name__=="__main__": unittest.main()
