import io
import json
import unittest
from unittest.mock import patch
from automation.remote_inference_client import RemoteInferenceJobClient
from automation.local_inference_worker import LocalInferenceWorker

class FakeResponse:
    def __init__(self,body): self.body=body
    def __enter__(self): return self
    def __exit__(self,*args): pass
    def read(self,n=-1): return self.body[:n]

class FakeOpener:
    def __init__(self,body): self.body=body; self.request=None; self.timeout=None
    def open(self,request,timeout): self.request=request; self.timeout=timeout; return FakeResponse(self.body)

class RemoteClientTests(unittest.TestCase):
    def setUp(self): self.client=RemoteInferenceJobClient("https://yuki.example","x"*32)
    def test_claim_parses_job_and_sends_device_auth(self):
        opener=FakeOpener(json.dumps({"job":{"job_id":"a"*32,"model_id":"local/model","input_text":"hello","lease_expires_at":"2030-01-01T00:00:00+00:00","lease_token":"t"*43}}).encode())
        with patch("urllib.request.build_opener",return_value=opener):
            job=self.client.claim_next()
        self.assertEqual(job.input_text,"hello")
        self.assertEqual(job.lease_token,"t"*43)
        self.assertEqual(opener.request.get_header("Authorization"),"Bearer "+"x"*32)
        self.assertTrue(opener.request.full_url.endswith("/v1/inference/claim"))
    def test_idle_claim(self):
        with patch("urllib.request.build_opener",return_value=FakeOpener(b'{"job":null}')):
            self.assertIsNone(self.client.claim_next())
    def test_renew_sends_claim_token_and_validates_response(self):
        job_id="a"*32
        opener=FakeOpener(json.dumps({
            "job_id":job_id,
            "lease_expires_at":"2030-01-01T00:02:00+00:00",
        }).encode())
        with patch("urllib.request.build_opener",return_value=opener):
            expiry=self.client.renew_job_lease(
                "x"*32,job_id,lease_token="t"*43,
            )
        self.assertEqual(expiry.job_id,job_id)
        self.assertEqual(expiry.lease_token,"t"*43)
        self.assertEqual(expiry.lease_expires_at,"2030-01-01T00:02:00+00:00")
        self.assertEqual(
            json.loads(opener.request.data),{"lease_token":"t"*43}
        )
        self.assertTrue(opener.request.full_url.endswith(
            f"/v1/inference/worker/jobs/{job_id}/renew"
        ))

    def test_renew_respects_worker_monotonic_deadline(self):
        import time
        job_id = "a" * 32
        opener = FakeOpener(json.dumps({
            "job_id": job_id,
            "lease_expires_at": "2030-01-01T00:02:00+00:00",
        }).encode())
        with patch("urllib.request.build_opener", return_value=opener):
            lease = self.client.renew_job_lease(
                "x" * 32, job_id, lease_token="t" * 43,
                deadline_monotonic=time.monotonic() + 2,
            )
        self.assertEqual(lease.job_id, job_id)
        self.assertEqual(lease.lease_token, "t" * 43)
        self.assertGreater(opener.timeout, 0)
        self.assertLessEqual(opener.timeout, 2)

    def test_renew_rejects_expired_worker_deadline_before_network(self):
        import time
        with patch("urllib.request.build_opener") as build_opener:
            with self.assertRaisesRegex(TimeoutError, "request_deadline_exceeded"):
                self.client.renew_job_lease(
                    "x" * 32, "a" * 32, lease_token="t" * 43,
                    deadline_monotonic=time.monotonic() - 1,
                )
        build_opener.assert_not_called()

    def test_renew_rejects_non_finite_worker_deadlines_before_network(self):
        import math
        with patch("urllib.request.build_opener") as build_opener:
            for deadline in (math.nan, math.inf, -math.inf):
                with self.subTest(deadline=deadline):
                    with self.assertRaisesRegex(ValueError, "invalid_request_deadline"):
                        self.client.renew_job_lease(
                            "x" * 32, "a" * 32, lease_token="t" * 43,
                            deadline_monotonic=deadline,
                        )
        build_opener.assert_not_called()

    def test_renew_rejects_mismatched_device_credential(self):
        with self.assertRaisesRegex(PermissionError,"device_credential_mismatch"):
            self.client.renew_job_lease(
                "y"*32,"a"*32,lease_token="t"*43,
            )

    def test_complete_sends_only_result(self):
        opener=FakeOpener(b'{"job":{"status":"succeeded"}}')
        with patch("urllib.request.build_opener",return_value=opener):
            self.client.complete_job("x"*32,"a"*32,lease_token="t"*43,result_text="ok")
        self.assertEqual(json.loads(opener.request.data),{"lease_token":"t"*43,"result_text":"ok"})
    def test_reject_insecure_remote_endpoint(self):
        with self.assertRaisesRegex(ValueError,"HTTPS"):
            RemoteInferenceJobClient("http://remote.example","x"*32)
    def test_reject_redirects_and_response_overflow(self):
        client=RemoteInferenceJobClient("https://yuki.example","x"*32,max_response_bytes=1024)
        with patch("urllib.request.build_opener",return_value=FakeOpener(b"x"*1025)):
            with self.assertRaises(RuntimeError): client.claim_next()
    def test_worker_accepts_transport_protocol(self):
        class Transport:
            lease_seconds=120
            def claim_next(self,token): return None
            def complete_job(self,*args,**kwargs): pass
            def renew_job_lease(self,*args,**kwargs): pass
        class Provider:
            timeout=45
        with self.assertRaisesRegex(TypeError,"OllamaProvider"):
            LocalInferenceWorker(Transport(),"x"*32,{"model":Provider()})

if __name__=="__main__": unittest.main()
