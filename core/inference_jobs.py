"""Persistent, owner-scoped inference jobs for paired Yuki devices."""
from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib, hmac, json, math, re, secrets, sqlite3, uuid, time
from pathlib import Path
from core.device_pairing import DevicePairingService
from core.device_resource_reservations import DeviceResourceReservationService, StaleReservation
from core.inference_payload_cipher import inference_reservation_operation_aad
from core.sqlite_file_security import prepare_private_sqlite_path
_MODEL=re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}$")
_DEVICE=re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
def _now(): return datetime.now(timezone.utc)
def _stamp(v):
 if not isinstance(v, datetime) or v.tzinfo is None or v.utcoffset() is None:
  raise ValueError("timestamp_must_be_timezone_aware_datetime")
 return v.astimezone(timezone.utc).isoformat()

def _is_utf8_bounded(value: str, maximum_bytes: int) -> bool:
 """Return false for oversized text and strings containing lone surrogates."""
 # UTF-8 encodes every Unicode code point to at least one byte. Reject by
 # character count first so hostile, very large strings are never duplicated
 # into a temporary encoded buffer merely to discover they exceed the limit.
 if len(value) > maximum_bytes:
  return False
 try:
  return len(value.encode("utf-8")) <= maximum_bytes
 except UnicodeEncodeError:
  return False

def _is_valid_reservation_secret(value: str) -> bool:
 """Match the resource ledger's high-entropy ASCII secret contract."""
 return isinstance(value,str) and 32 <= len(value) <= 256 and value.isascii()

@dataclass(frozen=True)
class InferenceJob:
 job_id:str; owner_id:str; model_id:str; device_id:str; status:str; input_text:str|None=field(repr=False); result_text:str|None=field(repr=False); error_code:str|None; created_at:str; updated_at:str; lease_expires_at:str|None; retry_of_job_id:str|None=None; lease_token:str|None=field(default=None, repr=False, compare=False); reservation_id:str|None=None; reservation_fencing_token:int|None=None
 def public_dict(self):
  """Return an explicit allowlist; new internal fields are private by default."""
  return {name:getattr(self,name) for name in (
   "job_id","owner_id","model_id","device_id","status","error_code",
   "created_at","updated_at","lease_expires_at","reservation_id","reservation_fencing_token","retry_of_job_id",
  )}

@dataclass(frozen=True)
class InferenceReservationOperation:
 operation_id:str
 owner_id:str
 job_id:str
 device_id:str
 idempotency_key:str
 operation_kind:str
 memory_bytes:int
 cpu_millicores:int
 gpu_memory_bytes:int
 state:str
 reservation_id:str|None
 fencing_token:int|None
 reservation_secret:str|None=field(default=None,repr=False,compare=False)
 completion_result:str|None=field(default=None,repr=False,compare=False)
 target_status:str|None=None
 error_code:str|None=None
 lease_token_hash:str|None=field(default=None,repr=False,compare=False)
 created_at:str=""
 updated_at:str=""
 def public_dict(self):
  return {name:getattr(self,name) for name in (
   "operation_id","owner_id","job_id","device_id","idempotency_key",
   "operation_kind","memory_bytes","cpu_millicores","gpu_memory_bytes",
   "state","reservation_id","fencing_token","target_status","error_code",
   "created_at","updated_at",
  )}

class InferenceJobService:
 def __init__(self,database_path,pairing,*,lease_seconds=120,max_jobs_per_owner=1000,clock=None,cipher=None,reservation_service=None):
  if not isinstance(pairing,DevicePairingService): raise TypeError("pairing must be a DevicePairingService")
  if type(lease_seconds)!=int or not 15<=lease_seconds<=3600: raise ValueError("invalid_lease_seconds")
  if type(max_jobs_per_owner)!=int or not 1<=max_jobs_per_owner<=100000: raise ValueError("invalid_max_jobs_per_owner")
  if reservation_service is not None and (
   not isinstance(reservation_service,DeviceResourceReservationService)
   or reservation_service.pairing_service is not pairing
  ):
   raise ValueError("reservation_service_must_share_pairing_service")
  if reservation_service is not None and reservation_service.lease_seconds != lease_seconds:
   raise ValueError("reservation_and_job_lease_durations_must_match")
  self.reservation_service=reservation_service
  self.database_path=prepare_private_sqlite_path(database_path); self.pairing=pairing; self.lease_seconds=lease_seconds; self.max_jobs_per_owner=max_jobs_per_owner; self.clock=clock or _now
  if cipher is not None and not all(callable(getattr(cipher,name,None)) for name in ("encrypt","decrypt")): raise TypeError("cipher_must_implement_authenticated_encrypt_decrypt")
  self._cipher=cipher
  if not callable(self.clock): raise TypeError("clock_must_be_callable")
  self._clock_now()
  if Path(self.database_path).resolve() != Path(pairing.database_path).expanduser().resolve():
   raise ValueError("inference_jobs_and_device_pairing_must_share_database")
  Path(self.database_path).parent.mkdir(parents=True,exist_ok=True)
  with self._connect() as db:
   db.execute("PRAGMA journal_mode=WAL")
   db.execute("""CREATE TABLE IF NOT EXISTS inference_jobs(job_id TEXT PRIMARY KEY,owner_id TEXT NOT NULL,model_id TEXT NOT NULL,device_id TEXT NOT NULL,status TEXT NOT NULL CHECK(status IN ('queued','running','succeeded','failed','cancelled')),input_text TEXT NOT NULL,result_text TEXT,error_code TEXT,created_at TEXT NOT NULL,updated_at TEXT NOT NULL,lease_expires_at TEXT,lease_token_hash TEXT)""")
   columns={row[1] for row in db.execute("PRAGMA table_info(inference_jobs)")}
   if "lease_token_hash" not in columns: db.execute("ALTER TABLE inference_jobs ADD COLUMN lease_token_hash TEXT")
   if "reservation_id" not in columns: db.execute("ALTER TABLE inference_jobs ADD COLUMN reservation_id TEXT")
   if "reservation_fencing_token" not in columns: db.execute("ALTER TABLE inference_jobs ADD COLUMN reservation_fencing_token INTEGER")
   for name,kind in (("input_key_id","TEXT"),("input_ciphertext","BLOB"),("result_key_id","TEXT"),("result_ciphertext","BLOB"),("retry_of_job_id","TEXT")):
    if name not in columns: db.execute(f"ALTER TABLE inference_jobs ADD COLUMN {name} {kind}")
   db.execute("""CREATE TABLE IF NOT EXISTS inference_reservation_operations(
    operation_id TEXT PRIMARY KEY CHECK(length(operation_id)=32 AND operation_id NOT GLOB '*[^0-9a-f]*'),
    owner_id TEXT NOT NULL,
    job_id TEXT NOT NULL CHECK(length(job_id)=32 AND job_id NOT GLOB '*[^0-9a-f]*'),
    device_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    operation_kind TEXT NOT NULL CHECK(operation_kind IN ('reserve','bind','renew','complete','cancel','release','reconcile')),
    memory_bytes INTEGER NOT NULL CHECK(memory_bytes BETWEEN 0 AND 1152921504606846976),
    cpu_millicores INTEGER NOT NULL CHECK(cpu_millicores BETWEEN 0 AND 1152921504606846976),
    gpu_memory_bytes INTEGER NOT NULL CHECK(gpu_memory_bytes BETWEEN 0 AND 1152921504606846976),
    state TEXT NOT NULL CHECK(state IN ('pending','completed','abandoned')),
    reservation_id TEXT,
    fencing_token INTEGER CHECK(fencing_token IS NULL OR fencing_token > 0),
    reservation_secret_key_id TEXT,
    reservation_secret_ciphertext BLOB,
    completion_result_key_id TEXT,
    completion_result_ciphertext BLOB,
    target_status TEXT CHECK(target_status IS NULL OR target_status IN ('succeeded','failed')),
    error_code TEXT,
    lease_token_hash TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(owner_id,idempotency_key),
    CHECK((reservation_secret_key_id IS NULL) = (reservation_secret_ciphertext IS NULL)),
    CHECK((completion_result_key_id IS NULL) = (completion_result_ciphertext IS NULL))
   )""")
   operation_columns={row[1] for row in db.execute("PRAGMA table_info(inference_reservation_operations)")}
   if "result_text" in operation_columns or "reservation_secret" in operation_columns:
    raise RuntimeError("plaintext_reservation_operation_journal_requires_explicit_migration")
   required_operation_columns={
    "operation_id","owner_id","job_id","device_id","idempotency_key","operation_kind",
    "memory_bytes","cpu_millicores","gpu_memory_bytes","state","reservation_id",
    "fencing_token","reservation_secret_key_id","reservation_secret_ciphertext",
    "completion_result_key_id","completion_result_ciphertext","target_status",
    "error_code","lease_token_hash","created_at","updated_at",
   }
   if not required_operation_columns.issubset(operation_columns):
    raise RuntimeError("reservation_operation_journal_schema_incompatible")
   db.execute("CREATE INDEX IF NOT EXISTS idx_reservation_operations_state ON inference_reservation_operations(state,updated_at)")
   db.execute("CREATE INDEX IF NOT EXISTS idx_jobs_owner ON inference_jobs(owner_id,created_at)")
   db.execute("CREATE INDEX IF NOT EXISTS idx_jobs_device_state ON inference_jobs(device_id,status,created_at)")
  if self._cipher is not None: self._migrate_plaintext_rows()
 @property
 def reservation_journal_encrypted(self):
  """Whether durable reservation secrets/outcomes are protected by a payload cipher."""
  return self._cipher is not None
 def _clock_now(self):
  value=self.clock()
  if not isinstance(value,datetime) or value.tzinfo is None or value.utcoffset() is None:
   raise ValueError("clock_must_return_timezone_aware_datetime")
  return value
 def _connect(self):
  db=sqlite3.connect(self.database_path,timeout=5)
  db.row_factory=sqlite3.Row
  db.execute("PRAGMA busy_timeout=5000")
  return _Connection(db)
 @staticmethod
 def _aad(job_id, owner_id, field_name):
  return json.dumps([1,job_id,owner_id,field_name],ensure_ascii=True,separators=(",",":")).encode("ascii")
 def _encrypt_payload(self, job_id, owner_id, field_name, value):
  key_id,ciphertext=self._cipher.encrypt(value.encode("utf-8"),associated_data=self._aad(job_id,owner_id,field_name))
  if not isinstance(key_id,str) or not key_id or not isinstance(ciphertext,bytes) or not ciphertext:
   raise ValueError("invalid_encrypted_inference_payload")
  return key_id,ciphertext
 def _decrypt_payload(self, job_id, owner_id, field_name, key_id, ciphertext):
  if not isinstance(key_id,str) or not isinstance(ciphertext,bytes):
   raise ValueError("invalid_encrypted_inference_payload")
  value=self._cipher.decrypt(key_id,ciphertext,associated_data=self._aad(job_id,owner_id,field_name))
  if not isinstance(value,bytes): raise ValueError("invalid_decrypted_inference_payload")
  return value.decode("utf-8")
 def _migrate_plaintext_rows(self):
  with self._connect() as db:
   db.execute("BEGIN IMMEDIATE")
   rows=db.execute("SELECT * FROM inference_jobs WHERE input_ciphertext IS NULL OR (result_text IS NOT NULL AND result_ciphertext IS NULL)").fetchall()
   for row in rows:
    if row["input_ciphertext"] is None:
     if row["input_key_id"] is not None: raise RuntimeError("inference_input_ciphertext_missing")
     key_id,ciphertext=self._encrypt_payload(row["job_id"],row["owner_id"],"input",row["input_text"])
     db.execute("UPDATE inference_jobs SET input_text='',input_key_id=?,input_ciphertext=? WHERE job_id=?",(key_id,ciphertext,row["job_id"]))
    if row["result_text"] is not None and row["result_ciphertext"] is None:
     if row["result_key_id"] is not None: raise RuntimeError("inference_result_ciphertext_missing")
     key_id,ciphertext=self._encrypt_payload(row["job_id"],row["owner_id"],"result",row["result_text"])
     db.execute("UPDATE inference_jobs SET result_text=NULL,result_key_id=?,result_ciphertext=? WHERE job_id=?",(key_id,ciphertext,row["job_id"]))
 def _job(self,row, *, lease_token=None):
  values=dict(row)
  values.pop("lease_token_hash",None)
  input_key=values.pop("input_key_id",None); input_cipher=values.pop("input_ciphertext",None)
  result_key=values.pop("result_key_id",None); result_cipher=values.pop("result_ciphertext",None)
  if self._cipher is not None and input_cipher is None and input_key is None:
   raise RuntimeError("inference_input_storage_inconsistent")
  if input_cipher is not None or input_key is not None:
   if self._cipher is None: raise RuntimeError("inference_payload_cipher_required")
   if input_cipher is None or input_key is None or values["input_text"] != "": raise ValueError("inference_input_storage_inconsistent")
   values["input_text"]=self._decrypt_payload(values["job_id"],values["owner_id"],"input",input_key,input_cipher)
  if self._cipher is not None and result_cipher is None and result_key is None and values["result_text"] is not None:
   raise RuntimeError("inference_result_storage_inconsistent")
  if result_cipher is not None or result_key is not None:
   if self._cipher is None: raise RuntimeError("inference_payload_cipher_required")
   if result_cipher is None or result_key is None or values["result_text"] is not None: raise ValueError("inference_result_storage_inconsistent")
   values["result_text"]=self._decrypt_payload(values["job_id"],values["owner_id"],"result",result_key,result_cipher)
  values["lease_token"]=lease_token
  return InferenceJob(**values)
 def _device(self,token):
  d=self.pairing.authenticate_device(token)
  if d is None: raise PermissionError("invalid_device_credential")
  return d
 def bind_reservation(self,owner_id,job_id,*,reservation_id,fencing_token):
  """Bind a queued job to its exact active owner/device/task reservation fence."""
  if self.reservation_service is None:
   raise RuntimeError("reservation_service_required")
  if (not isinstance(owner_id,str) or not owner_id.strip()
      or not _is_utf8_bounded(owner_id,128)):
   raise ValueError("invalid_owner")
  if not isinstance(job_id,str) or not re.fullmatch(r"[0-9a-f]{32}",job_id):
   raise ValueError("invalid_job_id")
  if not isinstance(reservation_id,str) or not re.fullmatch(r"[0-9a-f]{32}",reservation_id):
   raise ValueError("invalid_reservation_id")
  if type(fencing_token) is not int or fencing_token<1:
   raise ValueError("invalid_reservation_fencing_token")
  stamp=_stamp(self._clock_now())
  with self._connect() as db:
   db.execute("BEGIN IMMEDIATE")
   row=db.execute(
    "SELECT * FROM inference_jobs WHERE owner_id=? AND job_id=?",
    (owner_id,job_id),
   ).fetchone()
   if row is None:
    raise LookupError("job_not_found")
   if row["status"]!="queued":
    raise ValueError("job_not_bindable")
   already_bound=(
    row["reservation_id"] is not None
    or row["reservation_fencing_token"] is not None
   )
   if already_bound and (
    row["reservation_id"]!=reservation_id
    or row["reservation_fencing_token"]!=fencing_token
   ):
    raise ValueError("job_reservation_binding_conflict")
   if not self.pairing.owns_active_device_in_transaction(db,owner_id,row["device_id"]):
    raise PermissionError("device_not_owned_or_paired")
   def bind(_reservation):
    if already_bound:
     return db.execute(
      "SELECT * FROM inference_jobs WHERE owner_id=? AND job_id=?",
      (owner_id,job_id),
     ).fetchone()
    changed=db.execute(
     """UPDATE inference_jobs SET reservation_id=?,reservation_fencing_token=?,updated_at=?
        WHERE owner_id=? AND job_id=? AND status='queued'
          AND reservation_id IS NULL AND reservation_fencing_token IS NULL""",
     (reservation_id,fencing_token,stamp,owner_id,job_id),
    ).rowcount
    if changed!=1:
     raise ValueError("job_not_bindable")
    return db.execute(
     "SELECT * FROM inference_jobs WHERE owner_id=? AND job_id=?",
     (owner_id,job_id),
    ).fetchone()
   bound=self.reservation_service.with_active_reservation(
    owner_id,row["device_id"],job_id,reservation_id,fencing_token,bind,
   )
  return self._job(bound)
 def _with_reservation(self,row,operation):
  if self.reservation_service is None:
   return operation(None)
  reservation_id=row["reservation_id"]
  fencing_token=row["reservation_fencing_token"]
  if not reservation_id or type(fencing_token) is not int or fencing_token<1:
   raise ValueError("job_reservation_required")
  return self.reservation_service.with_active_reservation(
   row["owner_id"],row["device_id"],row["job_id"],
   reservation_id,fencing_token,operation,
  )
 def create_job(self,owner_id,*,model_id,device_id,input_text):
  if (not isinstance(owner_id,str) or not owner_id.strip()
      or not _is_utf8_bounded(owner_id,128)): raise ValueError("invalid_owner")
  if not isinstance(model_id,str) or not _MODEL.fullmatch(model_id): raise ValueError("invalid_model_id")
  if not isinstance(device_id,str) or not _DEVICE.fullmatch(device_id): raise ValueError("invalid_device_id")
  if (not isinstance(input_text,str) or not input_text.strip()
      or not _is_utf8_bounded(input_text,64000)): raise ValueError("invalid_input")
  now=self._clock_now(); stamp=_stamp(now); jid=uuid.uuid4().hex
  with self._connect() as db:
   db.execute("BEGIN IMMEDIATE")
   if not self.pairing.owns_active_device_in_transaction(db, owner_id, device_id):
    raise PermissionError("device_not_owned_or_paired")
   count=db.execute("SELECT COUNT(*) FROM inference_jobs WHERE owner_id=? AND status IN ('queued','running')",(owner_id,)).fetchone()[0]
   if count>=self.max_jobs_per_owner: raise ValueError("owner_job_limit_reached")
   input_key=input_cipher=None
   stored_input=input_text
   if self._cipher is not None:
    input_key,input_cipher=self._encrypt_payload(jid,owner_id,"input",input_text)
    stored_input=""
   db.execute("INSERT INTO inference_jobs(job_id,owner_id,model_id,device_id,status,input_text,result_text,error_code,created_at,updated_at,lease_expires_at,lease_token_hash,input_key_id,input_ciphertext) VALUES(?,?,?,?,?,?,?,?,?,?,?,NULL,?,?)",(jid,owner_id,model_id,device_id,"queued",stored_input,None,None,stamp,stamp,None,input_key,input_cipher))
   row=db.execute("SELECT * FROM inference_jobs WHERE job_id=?",(jid,)).fetchone()
  return self._job(row)
 def claim_next(self,device_token):
  now=self._clock_now(); stamp=_stamp(now); expiry=_stamp(now+timedelta(seconds=self.lease_seconds))
  with self._connect() as db:
   db.execute("BEGIN IMMEDIATE")
   device=self.pairing.authenticate_device_in_transaction(db, device_token)
   if device is None: raise PermissionError("invalid_device_credential")
   # Lease expiry is not proof that the original provider call stopped.
   # Interrupt each attempt and require an explicit owner-authorized retry with
   # a new job identity; never make uncertain work claimable automatically.
   expired_rows=db.execute(
    "SELECT * FROM inference_jobs WHERE device_id=? AND status='running' AND lease_expires_at<=? ORDER BY lease_expires_at,job_id",
    (device.device_id,stamp),
   ).fetchall()
   for expired in expired_rows:
    changed=db.execute(
     "UPDATE inference_jobs SET status='failed',error_code='lease_expired',lease_expires_at=NULL,lease_token_hash=NULL,updated_at=? WHERE job_id=? AND device_id=? AND status='running' AND lease_expires_at<=?",
     (stamp,expired["job_id"],device.device_id,stamp),
    ).rowcount
    if changed==1 and self.reservation_service is not None:
     self._enqueue_terminal_reservation_release(
      db,expired["owner_id"],expired["job_id"],expired["device_id"],
      stamp,"failed",expired,
     )
   if self.reservation_service is None:
    row=db.execute("SELECT * FROM inference_jobs WHERE device_id=? AND status='queued' ORDER BY created_at,job_id LIMIT 1",(device.device_id,)).fetchone()
   else:
    row=db.execute(
     """SELECT * FROM inference_jobs WHERE device_id=? AND status='queued'
        AND reservation_id IS NOT NULL AND reservation_fencing_token IS NOT NULL
        ORDER BY created_at,job_id LIMIT 1""",
     (device.device_id,),
    ).fetchone()
   if row is None: return None
   lease_token=secrets.token_urlsafe(32); lease_token_hash=hashlib.sha256(lease_token.encode("ascii")).hexdigest()
   def claim(_reservation):
    changed=db.execute(
     """UPDATE inference_jobs SET status='running',lease_expires_at=?,lease_token_hash=?,updated_at=?
        WHERE job_id=? AND status='queued' AND reservation_id IS ? AND reservation_fencing_token IS ?""",
     (expiry,lease_token_hash,stamp,row["job_id"],row["reservation_id"],row["reservation_fencing_token"]),
    ).rowcount
    if changed!=1: return None
    return db.execute("SELECT * FROM inference_jobs WHERE job_id=?",(row["job_id"],)).fetchone()
   try:
    claimed=self._with_reservation(row,claim)
   except StaleReservation:
    db.execute(
     """UPDATE inference_jobs SET status='failed',error_code='reservation_invalid',updated_at=?
        WHERE job_id=? AND status='queued'""",
     (stamp,row["job_id"]),
    )
    return None
   if claimed is None: return None
  return self._job(claimed, lease_token=lease_token)
 def renew_job_lease(self,device_token,job_id,*,lease_token,deadline_monotonic=None):
  """Extend a live claim without changing its fencing credential.

  Renewal is serialized with device authentication/revocation in the shared
  pairing/jobs database. When supplied, the monotonic deadline is checked
  after acquiring the write lock and again before transaction commit, so a
  delayed renewal cannot resurrect work after its provider operation deadline.
  """
  if not isinstance(job_id,str) or not re.fullmatch(r"[0-9a-f]{32}",job_id):
   raise ValueError("invalid_job_id")
  if not isinstance(lease_token,str) or not re.fullmatch(r"[A-Za-z0-9_-]{40,64}",lease_token):
   raise ValueError("invalid_lease_token")
  if deadline_monotonic is not None:
   if isinstance(deadline_monotonic,bool) or not isinstance(deadline_monotonic,(int,float)):
    raise ValueError("invalid_lease_renewal_deadline")
   try:
    finite_deadline=math.isfinite(float(deadline_monotonic))
   except (OverflowError,ValueError):
    finite_deadline=False
   if not finite_deadline or deadline_monotonic<=0:
    raise ValueError("invalid_lease_renewal_deadline")
  def check_deadline():
   if deadline_monotonic is not None and time.monotonic()>=deadline_monotonic:
    raise TimeoutError("job_lease_renewal_deadline_exceeded")
  supplied_hash=hashlib.sha256(lease_token.encode("ascii")).hexdigest()
  with self._connect() as db:
   db.execute("BEGIN IMMEDIATE")
   check_deadline()
   now=self._clock_now(); stamp=_stamp(now); expiry=_stamp(now+timedelta(seconds=self.lease_seconds))
   device=self.pairing.authenticate_device_in_transaction(db, device_token)
   if device is None: raise PermissionError("invalid_device_credential")
   row=db.execute("SELECT * FROM inference_jobs WHERE job_id=? AND device_id=?",(job_id,device.device_id)).fetchone()
   if row is None: raise LookupError("job_not_found")
   stored_hash=row["lease_token_hash"] or ""
   if (row["status"]!="running" or not row["lease_expires_at"]
       or row["lease_expires_at"]<=stamp
       or not hmac.compare_digest(stored_hash,supplied_hash)):
    raise ValueError("job_lease_expired_or_not_owned")
   check_deadline()
   renew_job=lambda _reservation: db.execute(
    "UPDATE inference_jobs SET lease_expires_at=?,updated_at=? WHERE job_id=? AND device_id=? AND status='running' AND lease_expires_at>? AND lease_token_hash=?",
    (expiry,stamp,job_id,device.device_id,stamp,supplied_hash),
   ).rowcount
   if self.reservation_service is not None and row["reservation_id"] is not None:
    changed=self.reservation_service.renew_active_reservation(
     row["owner_id"],row["device_id"],job_id,row["reservation_id"],
     row["reservation_fencing_token"],renew_job,
    )
   else:
    changed=self._with_reservation(row,renew_job)
   if changed!=1: raise ValueError("job_lease_expired_or_not_owned")
   updated=db.execute("SELECT * FROM inference_jobs WHERE job_id=?",(job_id,)).fetchone()
   check_deadline()
   db.execute("COMMIT")
  return self._job(updated,lease_token=lease_token)
 def complete_job(self,device_token,job_id,*,lease_token,result_text=None,error_code=None):
  if not isinstance(job_id,str) or not re.fullmatch(r"[0-9a-f]{32}",job_id): raise ValueError("invalid_job_id")
  if not isinstance(lease_token,str) or not re.fullmatch(r"[A-Za-z0-9_-]{40,64}",lease_token): raise ValueError("invalid_lease_token")
  if (result_text is None)==(error_code is None): raise ValueError("provide_exactly_one_result_or_error")
  if result_text is not None and (not isinstance(result_text,str) or not _is_utf8_bounded(result_text,256000)): raise ValueError("invalid_result")
  if error_code is not None and (not isinstance(error_code,str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}",error_code)): raise ValueError("invalid_error_code")
  stamp=_stamp(self._clock_now())
  with self._connect() as db:
   db.execute("BEGIN IMMEDIATE")
   device=self.pairing.authenticate_device_in_transaction(db, device_token)
   if device is None: raise PermissionError("invalid_device_credential")
   row=db.execute("SELECT * FROM inference_jobs WHERE job_id=? AND device_id=?",(job_id,device.device_id)).fetchone()
   if row is None: raise LookupError("job_not_found")
   supplied_hash=hashlib.sha256(lease_token.encode("ascii")).hexdigest()
   stored_hash=row["lease_token_hash"] or ""
   if row["status"]!="running" or not row["lease_expires_at"] or row["lease_expires_at"]<=stamp or not hmac.compare_digest(stored_hash,supplied_hash): raise ValueError("job_lease_expired_or_not_owned")
   state="succeeded" if result_text is not None else "failed"
   result_key=result_cipher=None
   stored_result=result_text
   if result_text is not None and self._cipher is not None:
    result_key,result_cipher=self._encrypt_payload(job_id,row["owner_id"],"result",result_text)
    stored_result=None
   changed=self._with_reservation(row,lambda _reservation: db.execute(
    "UPDATE inference_jobs SET status=?,result_text=?,error_code=?,lease_expires_at=NULL,lease_token_hash=NULL,updated_at=?,result_key_id=?,result_ciphertext=? WHERE job_id=? AND status='running' AND lease_token_hash=?",
    (state,stored_result,error_code,stamp,result_key,result_cipher,job_id,supplied_hash),
   ).rowcount)
   if changed != 1:
    raise ValueError("job_completion_transition_rejected")
   updated=db.execute("SELECT * FROM inference_jobs WHERE job_id=?",(job_id,)).fetchone()
   self._enqueue_terminal_reservation_release(
    db,row["owner_id"],job_id,row["device_id"],stamp,state,updated,
   )
  return self._job(updated)
 def _encrypt_reservation_operation_payload(self, operation_id, owner_id, job_id, operation_kind, field_name, value):
  if self._cipher is None: raise RuntimeError("inference_payload_cipher_required")
  if not isinstance(value,str): raise ValueError("invalid_reservation_operation_payload")
  aad=inference_reservation_operation_aad(operation_id,owner_id,job_id,operation_kind,field_name)
  key_id,ciphertext=self._cipher.encrypt(value.encode("utf-8"),associated_data=aad)
  if not isinstance(key_id,str) or not key_id or len(key_id)>128 or not isinstance(ciphertext,bytes) or not ciphertext:
   raise ValueError("invalid_encrypted_reservation_operation_payload")
  return key_id,ciphertext
 def _decrypt_reservation_operation_payload(self, row, field_name):
  key_column="reservation_secret_key_id" if field_name=="reservation_secret" else "completion_result_key_id"
  cipher_column="reservation_secret_ciphertext" if field_name=="reservation_secret" else "completion_result_ciphertext"
  key_id=row[key_column]; ciphertext=row[cipher_column]
  if key_id is None and ciphertext is None: return None
  if self._cipher is None: raise RuntimeError("inference_payload_cipher_required")
  if not isinstance(key_id,str) or not key_id or not isinstance(ciphertext,bytes) or not ciphertext:
   raise RuntimeError("reservation_operation_ciphertext_metadata_inconsistent")
  aad=inference_reservation_operation_aad(row["operation_id"],row["owner_id"],row["job_id"],row["operation_kind"],field_name)
  plaintext=self._cipher.decrypt(key_id,ciphertext,associated_data=aad)
  if not isinstance(plaintext,bytes): raise ValueError("invalid_decrypted_reservation_operation_payload")
  try: return plaintext.decode("utf-8")
  except UnicodeDecodeError: raise ValueError("invalid_decrypted_reservation_operation_payload") from None
 def _reservation_operation_from_row(self,row):
  secret=self._decrypt_reservation_operation_payload(row,"reservation_secret")
  result=self._decrypt_reservation_operation_payload(row,"completion_result")
  return InferenceReservationOperation(
   operation_id=row["operation_id"],owner_id=row["owner_id"],job_id=row["job_id"],
   device_id=row["device_id"],idempotency_key=row["idempotency_key"],
   operation_kind=row["operation_kind"],memory_bytes=row["memory_bytes"],
   cpu_millicores=row["cpu_millicores"],gpu_memory_bytes=row["gpu_memory_bytes"],
   state=row["state"],reservation_id=row["reservation_id"],fencing_token=row["fencing_token"],
   reservation_secret=secret,completion_result=result,target_status=row["target_status"],
   error_code=row["error_code"],lease_token_hash=row["lease_token_hash"],created_at=row["created_at"],updated_at=row["updated_at"],
  )
 def begin_reservation_operation(self,owner_id,job_id,*,device_id,idempotency_key,operation_kind,
                                 memory_bytes=0,cpu_millicores=0,gpu_memory_bytes=0,
                                 reservation_secret=None,completion_result=None,target_status=None,error_code=None,
                                 lease_token=None):
  """Persist an encrypted, idempotent operation intent in the jobs database.

  Repeating an owner/idempotency key with identical immutable inputs returns
  the original operation. Reusing it for different inputs is rejected.
  This method records intent only; it never calls the reservation provider.
  """
  if self._cipher is None: raise RuntimeError("inference_payload_cipher_required")
  if (not isinstance(owner_id,str) or not owner_id.strip()
      or not _is_utf8_bounded(owner_id,128)): raise ValueError("invalid_owner")
  if not isinstance(job_id,str) or not re.fullmatch(r"[0-9a-f]{32}",job_id): raise ValueError("invalid_job_id")
  if not isinstance(device_id,str) or not _DEVICE.fullmatch(device_id): raise ValueError("invalid_device_id")
  if (not isinstance(idempotency_key,str)
      or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}",idempotency_key)):
   raise ValueError("invalid_idempotency_key")
  if not isinstance(operation_kind,str) or operation_kind not in {"reserve","bind","renew","complete","cancel","release","reconcile"}: raise ValueError("invalid_reservation_operation_kind")
  for name,value in (("memory_bytes",memory_bytes),("cpu_millicores",cpu_millicores),("gpu_memory_bytes",gpu_memory_bytes)):
   if type(value)!=int or not 0<=value<=2**60: raise ValueError("invalid_"+name)
  if reservation_secret is not None and not _is_valid_reservation_secret(reservation_secret): raise ValueError("invalid_reservation_secret")
  if completion_result is not None and (not isinstance(completion_result,str) or not _is_utf8_bounded(completion_result,256000)): raise ValueError("invalid_completion_result")
  if target_status is not None and (not isinstance(target_status,str) or target_status not in {"succeeded","failed"}): raise ValueError("invalid_reservation_target_status")
  if error_code is not None and (not isinstance(error_code,str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}",error_code)): raise ValueError("invalid_error_code")
  if lease_token is not None and (not isinstance(lease_token,str) or not re.fullmatch(r"[A-Za-z0-9_-]{40,64}",lease_token)): raise ValueError("invalid_lease_token")
  if operation_kind in {"reserve","bind","renew"} and lease_token is None:
   raise ValueError("reservation_operation_requires_live_job_claim")
  stamp=_stamp(self._clock_now())
  lease_hash=hashlib.sha256(lease_token.encode("ascii")).hexdigest() if lease_token is not None else None
  with self._connect() as db:
   db.execute("BEGIN IMMEDIATE")
   job=db.execute("SELECT owner_id,device_id,status,lease_expires_at,lease_token_hash FROM inference_jobs WHERE job_id=?",(job_id,)).fetchone()
   if job is None or job["owner_id"]!=owner_id or job["device_id"]!=device_id: raise LookupError("reservation_operation_job_binding_not_found")
   if lease_hash is not None and (job["status"]!="running" or not job["lease_expires_at"] or job["lease_expires_at"]<=stamp or not hmac.compare_digest(job["lease_token_hash"] or "",lease_hash)):
    raise ValueError("job_lease_expired_or_not_owned")
   existing=db.execute("SELECT * FROM inference_reservation_operations WHERE owner_id=? AND idempotency_key=?",(owner_id,idempotency_key)).fetchone()
   if existing is not None:
    candidate=self._reservation_operation_from_row(existing)
    same=(candidate.job_id==job_id and candidate.device_id==device_id and candidate.operation_kind==operation_kind
      and candidate.memory_bytes==memory_bytes and candidate.cpu_millicores==cpu_millicores
      and candidate.gpu_memory_bytes==gpu_memory_bytes and candidate.reservation_secret==reservation_secret
      and candidate.completion_result==completion_result and candidate.target_status==target_status
      and candidate.error_code==error_code and candidate.lease_token_hash==lease_hash)
    if not same: raise ValueError("reservation_operation_idempotency_conflict")
    return candidate
   operation_id=uuid.uuid4().hex
   secret_key=secret_cipher=result_key=result_cipher=None
   if reservation_secret is not None:
    secret_key,secret_cipher=self._encrypt_reservation_operation_payload(operation_id,owner_id,job_id,operation_kind,"reservation_secret",reservation_secret)
   if completion_result is not None:
    result_key,result_cipher=self._encrypt_reservation_operation_payload(operation_id,owner_id,job_id,operation_kind,"completion_result",completion_result)
   db.execute("""INSERT INTO inference_reservation_operations(
    operation_id,owner_id,job_id,device_id,idempotency_key,operation_kind,
    memory_bytes,cpu_millicores,gpu_memory_bytes,state,reservation_id,fencing_token,
    reservation_secret_key_id,reservation_secret_ciphertext,completion_result_key_id,
    completion_result_ciphertext,target_status,error_code,lease_token_hash,created_at,updated_at
   ) VALUES(?,?,?,?,?,?,?,?,?,'pending',NULL,NULL,?,?,?,?,?,?,?,?,?)""",
   (operation_id,owner_id,job_id,device_id,idempotency_key,operation_kind,memory_bytes,cpu_millicores,
    gpu_memory_bytes,secret_key,secret_cipher,result_key,result_cipher,target_status,error_code,lease_hash,stamp,stamp))
   row=db.execute("SELECT * FROM inference_reservation_operations WHERE operation_id=?",(operation_id,)).fetchone()
  return self._reservation_operation_from_row(row)
 def _assert_operation_claim_live(self,db,operation,stamp):
  """Fence journal outcomes to the exact live job claim when one was recorded."""
  if operation.lease_token_hash is None:
   return
  job=db.execute("SELECT status,lease_expires_at,lease_token_hash FROM inference_jobs WHERE job_id=? AND owner_id=? AND device_id=?",
                 (operation.job_id,operation.owner_id,operation.device_id)).fetchone()
  if (job is None or job["status"]!="running" or not job["lease_expires_at"]
      or job["lease_expires_at"]<=stamp
      or not hmac.compare_digest(job["lease_token_hash"] or "",operation.lease_token_hash)):
   raise ValueError("job_lease_expired_or_not_owned")

 def record_reservation_operation_outcome(self,owner_id,operation_id,*,lease_token,
                                                reservation_id,fencing_token,reservation_secret=None):
  """Persist a provider reservation identity while the operation remains pending.

  This closes the crash window between a successful provider reserve/bind/renew
  and the later terminal journal acknowledgement. The caller must present the
  exact original job-lease credential used to create the operation. Its hash is
  checked against the immutable journal claim binding, even after lease expiry.
  The provider call must use its own idempotency key; this method never invokes
  or retries that call.
  """
  if self._cipher is None: raise RuntimeError("inference_payload_cipher_required")
  if (not isinstance(owner_id,str) or not owner_id.strip()
      or not _is_utf8_bounded(owner_id,128)):
   raise ValueError("invalid_owner")
  if not isinstance(operation_id,str) or not re.fullmatch(r"[0-9a-f]{32}",operation_id):
   raise ValueError("invalid_reservation_operation_id")
  if not isinstance(lease_token,str) or not re.fullmatch(r"[A-Za-z0-9_-]{40,64}",lease_token):
   raise ValueError("invalid_lease_token")
  supplied_lease_hash=hashlib.sha256(lease_token.encode("ascii")).hexdigest()
  if not isinstance(reservation_id,str) or not re.fullmatch(r"[0-9a-f]{32}",reservation_id):
   raise ValueError("invalid_reservation_id")
  if type(fencing_token)!=int or fencing_token<=0:
   raise ValueError("invalid_reservation_fencing_token")
  if reservation_secret is not None and not _is_valid_reservation_secret(reservation_secret):
   raise ValueError("invalid_reservation_secret")
  stamp=_stamp(self._clock_now())
  with self._connect() as db:
   db.execute("BEGIN IMMEDIATE")
   row=db.execute(
    "SELECT * FROM inference_reservation_operations WHERE owner_id=? AND operation_id=?",
    (owner_id,operation_id)
   ).fetchone()
   if row is None: raise LookupError("reservation_operation_not_found")
   current=self._reservation_operation_from_row(row)
   # Reject non-provider operations before checking the provider capability;
   # these operations can never legitimately carry a provider result.
   if current.operation_kind not in {"reserve","bind","renew"}:
    raise ValueError("reservation_operation_kind_cannot_bind_provider_reservation")
   if (current.lease_token_hash is None
       or not hmac.compare_digest(current.lease_token_hash,supplied_lease_hash)):
    raise PermissionError("reservation_provider_outcome_not_authorized")
   # This method is called by the trusted provider adapter to persist a
   # definitive provider fact. Recording that fact is recovery bookkeeping,
   # not permission for the expired worker to continue executing. The
   # operation's owner/job/device binding and pending state are still checked.
   if current.state!="pending":
    raise ValueError("reservation_operation_state_conflict")
   if current.reservation_id is not None and (
    current.reservation_id!=reservation_id or current.fencing_token!=fencing_token
   ):
    raise ValueError("reservation_operation_provider_outcome_conflict")
   if current.reservation_id is None and current.fencing_token is not None:
    raise RuntimeError("reservation_operation_provider_outcome_inconsistent")
   if reservation_secret is not None and current.reservation_secret is not None:
    if not hmac.compare_digest(current.reservation_secret.encode("utf-8"),reservation_secret.encode("utf-8")):
     raise ValueError("reservation_operation_provider_secret_conflict")
   secret_key=secret_cipher=None
   if reservation_secret is not None and current.reservation_secret is None:
    secret_key,secret_cipher=self._encrypt_reservation_operation_payload(
     operation_id,owner_id,current.job_id,current.operation_kind,"reservation_secret",reservation_secret
    )
   changed=db.execute("""UPDATE inference_reservation_operations
    SET reservation_id=?,fencing_token=?,
        reservation_secret_key_id=COALESCE(?,reservation_secret_key_id),
        reservation_secret_ciphertext=COALESCE(?,reservation_secret_ciphertext),
        updated_at=?
    WHERE owner_id=? AND operation_id=? AND state='pending'
      AND (reservation_id IS NULL OR (reservation_id=? AND fencing_token=?))""",
    (reservation_id,fencing_token,secret_key,secret_cipher,stamp,owner_id,operation_id,
     reservation_id,fencing_token)).rowcount
   if changed!=1: raise ValueError("reservation_operation_provider_outcome_conflict")
   updated=db.execute(
    "SELECT * FROM inference_reservation_operations WHERE owner_id=? AND operation_id=?",
    (owner_id,operation_id)
   ).fetchone()
  return self._reservation_operation_from_row(updated)

 def transition_reservation_operation(self,owner_id,operation_id,*,state,expected_state="pending",
                                      reservation_id=None,fencing_token=None,
                                      completion_result=None,target_status=None,error_code=None):
  """Atomically finish an operation intent with compare-and-set semantics.

  This records provider outcomes only; callers must perform provider actions
  under their own idempotency/fencing contract before committing the outcome.
  Replays of the exact terminal outcome are idempotent; conflicting outcomes
  or stale expected states are rejected.
  """
  if self._cipher is None: raise RuntimeError("inference_payload_cipher_required")
  if (not isinstance(owner_id,str) or not owner_id.strip()
      or not _is_utf8_bounded(owner_id,128)):
   raise ValueError("invalid_owner")
  if not isinstance(operation_id,str) or not re.fullmatch(r"[0-9a-f]{32}",operation_id):
   raise ValueError("invalid_reservation_operation_id")
  if not isinstance(expected_state,str) or expected_state!="pending": raise ValueError("invalid_expected_reservation_operation_state")
  if not isinstance(state,str) or state not in {"completed","abandoned"}: raise ValueError("invalid_reservation_operation_state")
  if reservation_id is not None and (not isinstance(reservation_id,str) or not re.fullmatch(r"[0-9a-f]{32}",reservation_id)):
   raise ValueError("invalid_reservation_id")
  if fencing_token is not None and (type(fencing_token)!=int or fencing_token<=0):
   raise ValueError("invalid_reservation_fencing_token")
  if completion_result is not None and (not isinstance(completion_result,str) or not _is_utf8_bounded(completion_result,256000)):
   raise ValueError("invalid_completion_result")
  if target_status is not None and (not isinstance(target_status,str) or target_status not in {"succeeded","failed"}):
   raise ValueError("invalid_reservation_target_status")
  if error_code is not None and (not isinstance(error_code,str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}",error_code)):
   raise ValueError("invalid_error_code")
  if state=="abandoned" and any(value is not None for value in (
   reservation_id,fencing_token,completion_result,target_status
  )):
   raise ValueError("abandoned_reservation_operation_cannot_bind_outcome")
  stamp=_stamp(self._clock_now())
  with self._connect() as db:
   db.execute("BEGIN IMMEDIATE")
   row=db.execute("SELECT * FROM inference_reservation_operations WHERE owner_id=? AND operation_id=?",(owner_id,operation_id)).fetchone()
   if row is None: raise LookupError("reservation_operation_not_found")
   current=self._reservation_operation_from_row(row)
   if current.reservation_id is None and current.fencing_token is not None:
    raise RuntimeError("reservation_operation_provider_outcome_inconsistent")
   # A reserve/bind/renew operation may be acknowledged after the job claim
   # expires only when its fenced provider identity was already durably
   # recorded. This closes the late-response cleanup window without allowing
   # a stale worker to publish a job result or start another provider action.
   late_provider_ack=(
    current.operation_kind in {"reserve","bind","renew"}
    and state=="completed"
    and current.reservation_id is not None
    and current.fencing_token is not None
    and current.error_code is None
    and completion_result is None
    and target_status is None
    and error_code is None
   )
   if not late_provider_ack:
    self._assert_operation_claim_live(db,current,stamp)
   if current.state==state:
    same=(current.reservation_id==(reservation_id if reservation_id is not None else current.reservation_id)
      and current.fencing_token==(fencing_token if fencing_token is not None else current.fencing_token)
      and current.completion_result==(completion_result if completion_result is not None else current.completion_result)
      and current.target_status==(target_status if target_status is not None else current.target_status)
      and current.error_code==(error_code if error_code is not None else current.error_code))
    if same: return current
    raise ValueError("reservation_operation_terminal_conflict")
   if current.reservation_id is not None and reservation_id is not None and current.reservation_id!=reservation_id:
    if current.state==state:
     raise ValueError("reservation_operation_terminal_conflict")
    raise ValueError("reservation_operation_provider_outcome_conflict")
   if current.fencing_token is not None and fencing_token is not None and current.fencing_token!=fencing_token:
    if current.state==state:
     raise ValueError("reservation_operation_terminal_conflict")
    raise ValueError("reservation_operation_provider_outcome_conflict")
   if current.state!=expected_state:
    raise ValueError("reservation_operation_state_conflict")
   if state=="abandoned" and (
    current.reservation_id is not None or current.fencing_token is not None
    or current.completion_result is not None or current.target_status is not None
   ):
    raise ValueError("abandoned_reservation_operation_cannot_bind_outcome")
   if state=="completed" and current.operation_kind in {"reserve","bind","renew"}:
    final_reservation_id=reservation_id or current.reservation_id
    final_fence=fencing_token if fencing_token is not None else current.fencing_token
    if not final_reservation_id or final_fence is None:
     raise ValueError("reservation_operation_requires_fenced_reservation")
   else:
    final_reservation_id=reservation_id if reservation_id is not None else current.reservation_id
    final_fence=fencing_token if fencing_token is not None else current.fencing_token
   result_key=result_cipher=None
   if completion_result is not None:
    result_key,result_cipher=self._encrypt_reservation_operation_payload(
     operation_id,owner_id,current.job_id,current.operation_kind,"completion_result",completion_result)
   changed=db.execute("""UPDATE inference_reservation_operations
    SET state=?,reservation_id=?,fencing_token=?,
        completion_result_key_id=COALESCE(?,completion_result_key_id),
        completion_result_ciphertext=COALESCE(?,completion_result_ciphertext),
        target_status=COALESCE(?,target_status),error_code=COALESCE(?,error_code),updated_at=?
    WHERE owner_id=? AND operation_id=? AND state=?""",
    (state,final_reservation_id,final_fence,result_key,result_cipher,target_status,error_code,
     stamp,owner_id,operation_id,expected_state)).rowcount
   if changed!=1: raise ValueError("reservation_operation_state_conflict")
   updated=db.execute("SELECT * FROM inference_reservation_operations WHERE owner_id=? AND operation_id=?",(owner_id,operation_id)).fetchone()
  return self._reservation_operation_from_row(updated)

 def reconcile_pending_reservation_releases(self,reservation_service,*,limit=100):
  """Release a bounded batch of durable cancellation intents.

  Lock order is pairing/jobs database first, reservation ledger second. The
  exact owner, device, job-as-task, reservation ID and fencing token are
  checked by the ledger while the journal acknowledgement is committed in
  the caller's jobs transaction. Replays are safe if either database commit
  is interrupted.
  """
  if type(limit)!=int or not 1<=limit<=1000:
   raise ValueError("invalid_reservation_release_reconcile_limit")
  release_active=getattr(reservation_service,"release_active_reservation",None)
  if not callable(release_active):
   raise TypeError("reservation_service_must_support_fenced_release")
  if self._cipher is None:
   raise RuntimeError("inference_payload_cipher_required")
  with self._connect() as db:
   rows=db.execute(
    """SELECT operation_id FROM inference_reservation_operations
       WHERE state='pending' AND operation_kind='release'
       ORDER BY created_at,operation_id LIMIT ?""",(limit,)
   ).fetchall()
  processed=0
  for candidate in rows:
   with self._connect() as db:
    db.execute("BEGIN IMMEDIATE")
    row=db.execute(
     """SELECT * FROM inference_reservation_operations
        WHERE operation_id=? AND operation_kind='release' AND state='pending'""",
     (candidate["operation_id"],)
    ).fetchone()
    if row is None:
     continue
    operation=self._reservation_operation_from_row(row)
    if (not operation.reservation_id or type(operation.fencing_token)!=int
        or operation.fencing_token<=0
        or not isinstance(operation.owner_id,str) or not operation.owner_id.strip()
        or len(operation.owner_id)>128
        or not _DEVICE.fullmatch(operation.device_id)
        or not re.fullmatch(r"[0-9a-f]{32}",operation.job_id)):
     raise RuntimeError("pending_reservation_release_identity_incomplete")
    job=db.execute(
     "SELECT owner_id,device_id,status FROM inference_jobs WHERE job_id=?",
     (operation.job_id,)
    ).fetchone()
    if (job is None or job["owner_id"]!=operation.owner_id
        or job["device_id"]!=operation.device_id
        or job["status"] not in {"cancelled","succeeded","failed"}):
     raise RuntimeError("pending_reservation_release_job_binding_invalid")
    stamp=_stamp(self._clock_now())
    def acknowledge(ledger_row):
     if (ledger_row.get("owner_id")!=operation.owner_id
         or ledger_row.get("device_id")!=operation.device_id
         or ledger_row.get("task_id")!=operation.job_id
         or ledger_row.get("reservation_id")!=operation.reservation_id
         or int(ledger_row.get("fencing_token",0))!=operation.fencing_token
         or ledger_row.get("status") not in {"active","released","expired"}):
      raise RuntimeError("reservation_release_ledger_identity_mismatch")
     changed=db.execute(
      """UPDATE inference_reservation_operations
         SET state='completed',updated_at=?
         WHERE owner_id=? AND operation_id=? AND operation_kind='release'
           AND state='pending' AND reservation_id=? AND fencing_token=?""",
      (stamp,operation.owner_id,operation.operation_id,
       operation.reservation_id,operation.fencing_token)
     ).rowcount
     if changed!=1:
      raise ValueError("reservation_release_journal_transition_conflict")
     return True
    release_active(
     operation.owner_id,operation.device_id,operation.job_id,
     operation.reservation_id,operation.fencing_token,acknowledge,
    )
    processed+=1
  with self._connect() as db:
   remaining=db.execute(
    "SELECT COUNT(*) FROM inference_reservation_operations WHERE state='pending' AND operation_kind='release'"
   ).fetchone()[0]
  return {"processed":processed,"remaining":int(remaining)}

 def get_reservation_operation(self,owner_id,operation_id):
  if (not isinstance(owner_id,str) or not owner_id.strip()
      or not _is_utf8_bounded(owner_id,128)): raise ValueError("invalid_owner")
  if not isinstance(operation_id,str) or not re.fullmatch(r"[0-9a-f]{32}",operation_id): raise ValueError("invalid_reservation_operation_id")
  with self._connect() as db:
   row=db.execute("SELECT * FROM inference_reservation_operations WHERE owner_id=? AND operation_id=?",(owner_id,operation_id)).fetchone()
  return self._reservation_operation_from_row(row) if row else None
 def list_pending_reservation_operations(self,*,limit=50):
  if type(limit)!=int or not 1<=limit<=100: raise ValueError("invalid_limit")
  if self._cipher is None: raise RuntimeError("inference_payload_cipher_required")
  with self._connect() as db:
   rows=db.execute("SELECT * FROM inference_reservation_operations WHERE state='pending' ORDER BY created_at,operation_id LIMIT ?",(limit,)).fetchall()
  return [self._reservation_operation_from_row(row) for row in rows]

 def retry_job(self,owner_id,job_id):
  """Create a new execution with explicit owner-scoped retry lineage.

  owner_id must come from the authenticated owner context at the API boundary.
  The original terminal job is immutable; this method never resets it to queued.
  """
  if (not isinstance(owner_id,str) or not owner_id.strip()
      or not _is_utf8_bounded(owner_id,128)):
   raise ValueError("invalid_owner")
  if not isinstance(job_id,str) or not re.fullmatch(r"[0-9a-f]{32}",job_id):
   raise ValueError("invalid_job_id")
  stamp=_stamp(self._clock_now()); retry_id=uuid.uuid4().hex
  with self._connect() as db:
   db.execute("BEGIN IMMEDIATE")
   source=db.execute("SELECT * FROM inference_jobs WHERE owner_id=? AND job_id=?",(owner_id,job_id)).fetchone()
   if source is None: raise LookupError("job_not_found")
   if source["status"]!="failed":
    raise ValueError("only_failed_jobs_can_be_retried")
   if not self.pairing.owns_active_device_in_transaction(db,owner_id,source["device_id"]):
    raise PermissionError("device_not_owned_or_paired")
   active=db.execute("SELECT COUNT(*) FROM inference_jobs WHERE owner_id=? AND status IN ('queued','running')",(owner_id,)).fetchone()[0]
   if active>=self.max_jobs_per_owner: raise ValueError("owner_job_limit_reached")
   original=self._job(source)
   input_key=input_cipher=None
   stored_input=original.input_text
   if self._cipher is not None:
    input_key,input_cipher=self._encrypt_payload(retry_id,owner_id,"input",original.input_text)
    stored_input=""
   db.execute(
    "INSERT INTO inference_jobs(job_id,owner_id,model_id,device_id,status,input_text,result_text,error_code,created_at,updated_at,lease_expires_at,lease_token_hash,input_key_id,input_ciphertext,result_key_id,result_ciphertext,retry_of_job_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,NULL,?,?,NULL,NULL,?)",
    (retry_id,owner_id,source["model_id"],source["device_id"],"queued",stored_input,None,None,stamp,stamp,None,input_key,input_cipher,job_id),
   )
   created=db.execute("SELECT * FROM inference_jobs WHERE job_id=?",(retry_id,)).fetchone()
  return self._job(created)
 def _enqueue_terminal_reservation_release(self,db,owner_id,job_id,device_id,stamp,terminal_status,job_row=None):
  """Persist an idempotent release intent in the job transaction.

  A pending reserve/bind/renew without a provider identity is ambiguous and
  blocks terminalization. Prefer the reservation identity bound to the job;
  otherwise recover the latest durable provider outcome from the operation
  journal. The release reconciler performs the cross-database compensation.
  """
  unresolved=db.execute("""SELECT operation_id FROM inference_reservation_operations
   WHERE owner_id=? AND job_id=? AND device_id=?
     AND operation_kind IN ('reserve','bind','renew')
     AND state='pending' AND reservation_id IS NULL
   ORDER BY created_at,operation_id LIMIT 1""",
   (owner_id,job_id,device_id)).fetchone()
  if unresolved is not None:
   reason = ("cancel_blocked_by_unresolved_reservation_operation"
             if terminal_status == "cancelled"
             else "terminal_transition_blocked_by_unresolved_reservation_operation")
   raise RuntimeError(reason)
  source=None
  reservation_id=job_row["reservation_id"] if job_row is not None else None
  fencing_token=job_row["reservation_fencing_token"] if job_row is not None else None
  memory_bytes=cpu_millicores=gpu_memory_bytes=0
  if not reservation_id:
   source=db.execute("""SELECT * FROM inference_reservation_operations
    WHERE owner_id=? AND job_id=? AND device_id=?
      AND operation_kind IN ('reserve','bind','renew')
      AND state IN ('pending','completed') AND reservation_id IS NOT NULL
    ORDER BY updated_at DESC,created_at DESC,operation_id DESC LIMIT 1""",
    (owner_id,job_id,device_id)).fetchone()
   if source is None:
    return
   reservation_id=source["reservation_id"]
   fencing_token=source["fencing_token"]
   memory_bytes=source["memory_bytes"]
   cpu_millicores=source["cpu_millicores"]
   gpu_memory_bytes=source["gpu_memory_bytes"]
  if type(fencing_token)!=int or fencing_token<=0:
   raise RuntimeError("known_reservation_missing_fencing_token")
  idempotency_key=f"terminal-release:{terminal_status}:{job_id}:{reservation_id}:{fencing_token}"
  existing=db.execute(
   "SELECT * FROM inference_reservation_operations WHERE owner_id=? AND idempotency_key=?",
   (owner_id,idempotency_key),
  ).fetchone()
  if existing is not None:
   if (existing["operation_kind"]!="release" or existing["job_id"]!=job_id
       or existing["device_id"]!=device_id or existing["reservation_id"]!=reservation_id
       or existing["fencing_token"]!=fencing_token):
    raise RuntimeError("terminal_reservation_release_idempotency_conflict")
   return
  reservation_secret=self._decrypt_reservation_operation_payload(source,"reservation_secret") if source is not None else None
  operation_id=uuid.uuid4().hex
  secret_key=secret_cipher=None
  if reservation_secret is not None:
   secret_key,secret_cipher=self._encrypt_reservation_operation_payload(
    operation_id,owner_id,job_id,"release","reservation_secret",reservation_secret
   )
  db.execute("""INSERT INTO inference_reservation_operations(
   operation_id,owner_id,job_id,device_id,idempotency_key,operation_kind,
   memory_bytes,cpu_millicores,gpu_memory_bytes,state,reservation_id,fencing_token,
   reservation_secret_key_id,reservation_secret_ciphertext,completion_result_key_id,
   completion_result_ciphertext,target_status,error_code,lease_token_hash,created_at,updated_at
  ) VALUES(?,?,?,?,?,?,?,?,?,'pending',?,?,?,?,NULL,NULL,NULL,NULL,NULL,?,?)""",
  (operation_id,owner_id,job_id,device_id,idempotency_key,"release",
   memory_bytes,cpu_millicores,gpu_memory_bytes,
   reservation_id,fencing_token,secret_key,secret_cipher,stamp,stamp))

 def revoke_device_jobs_in_transaction(self,db,owner_id,device_id):
  """Fence jobs and worker-owned journal acknowledgements for a revoked device.

  The caller must hold the pairing database's BEGIN IMMEDIATE transaction.
  Pending reservation operations remain durable reconciliation work because
  their provider outcome may be unknown. They are never abandoned or replayed.
  """
  if not isinstance(owner_id,str) or not owner_id.strip() or len(owner_id)>128:
   raise ValueError("invalid_owner")
  if not isinstance(device_id,str) or not _DEVICE.fullmatch(device_id):
   raise ValueError("invalid_device_id")
  if not isinstance(db,sqlite3.Connection) or not db.in_transaction:
   raise ValueError("active_pairing_database_transaction_required")
  stamp=_stamp(self._clock_now())
  changed=db.execute(
   """UPDATE inference_jobs
      SET status='failed',error_code='device_revoked',
          lease_expires_at=NULL,lease_token_hash=NULL,updated_at=?
      WHERE owner_id=? AND device_id=? AND status IN ('queued','running')""",
   (stamp,owner_id,device_id),
  ).rowcount
  db.execute(
   """UPDATE inference_reservation_operations
      SET lease_token_hash=NULL,
          error_code=COALESCE(error_code,'device_revoked_reconciliation_required'),
          updated_at=?
      WHERE owner_id=? AND device_id=? AND state='pending'
        AND operation_kind IN ('reserve','bind','renew')""",
   (stamp,owner_id,device_id),
  )
  return changed

 def cancel_job(self,owner_id,job_id):
  if (not isinstance(owner_id,str) or not owner_id.strip()
      or not _is_utf8_bounded(owner_id,128)):
   raise ValueError("invalid_owner")
  if not isinstance(job_id,str) or not re.fullmatch(r"[0-9a-f]{32}",job_id):
   raise ValueError("invalid_job_id")
  stamp=_stamp(self._clock_now())
  with self._connect() as db:
   db.execute("BEGIN IMMEDIATE")
   job=db.execute(
    "SELECT * FROM inference_jobs WHERE owner_id=? AND job_id=?",
    (owner_id,job_id),
   ).fetchone()
   if job is None:
    return False
   changed=db.execute("UPDATE inference_jobs SET status='cancelled',lease_expires_at=NULL,lease_token_hash=NULL,updated_at=? WHERE owner_id=? AND job_id=? AND status IN ('queued','running')",(stamp,owner_id,job_id)).rowcount
   if changed!=1:
    return False
   self._enqueue_terminal_reservation_release(
    db,owner_id,job_id,job["device_id"],stamp,"cancelled",job,
   )
   return True
 def get_job(self,owner_id,job_id):
  if not isinstance(owner_id,str) or not owner_id.strip() or len(owner_id)>128:
   raise ValueError("invalid_owner")
  if not isinstance(job_id,str) or not re.fullmatch(r"[0-9a-f]{32}",job_id):
   raise ValueError("invalid_job_id")
  self._clock_now()
  with self._connect() as db: row=db.execute("SELECT * FROM inference_jobs WHERE owner_id=? AND job_id=?",(owner_id,job_id)).fetchone()
  return self._job(row) if row else None
 def list_jobs(self,owner_id,*,limit=100):
  if not isinstance(owner_id,str) or not owner_id.strip() or len(owner_id)>128:
   raise ValueError("invalid_owner")
  if type(limit)!=int or not 1<=limit<=100: raise ValueError("invalid_limit")
  # Validate the injected clock on every service operation, not only writes.
  self._clock_now()
  with self._connect() as db: rows=db.execute("SELECT * FROM inference_jobs WHERE owner_id=? ORDER BY created_at DESC LIMIT ?",(owner_id,limit)).fetchall()
  return [self._job(r) for r in rows]


class _Connection:
 """Commit/rollback and always close SQLite connections on every platform."""
 def __init__(self, connection):
  self.connection=connection
 def __enter__(self):
  return self.connection
 def __exit__(self, exc_type, exc, tb):
  try:
   if exc_type is None:
    self.connection.commit()
   else:
    self.connection.rollback()
  finally:
   self.connection.close()
  return False
