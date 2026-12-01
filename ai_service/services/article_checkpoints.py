"""Atomic per-run checkpoints; model output must survive later validation/report failures."""
from pathlib import Path
import json
import os
import uuid
import hashlib
from contextvars import ContextVar
from functools import wraps

_active_run = ContextVar("article_checkpoint_run", default=None)

def fingerprint(value):
    """Stable input digest; not a substitute for source/professional review."""
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()

def checkpointed(function):
    """Attach the per-run checkpoint to failures without losing validated output."""
    @wraps(function)
    def wrapped(*args, **kwargs):
        context = {}
        token = _active_run.set(context)
        try:
            return function(*args, **kwargs)
        except Exception as error:
            folder = context.get("folder")
            if folder is not None:
                error.checkpoint_path = str(folder)
                error.checkpoint_id = folder.name
                try:
                    state_path = folder / "state.json"
                    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
                    state["error_type"] = type(error).__name__
                    state["failed_stage"] = state.get("status", "initializing")
                    # A report export failure must not invalidate a saved, checked result.
                    if state.get("status") not in ("validated", "draft_failed"):
                        state["status"] = "failed"
                    save(folder, "state.json", state)
                except Exception:
                    # Keep the original exception and raw draft if storage itself fails.
                    pass
            raise
        finally:
            _active_run.reset(token)
    return wrapped

def new_run(output_directory):
    folder=Path(output_directory)/('run-'+uuid.uuid4().hex)
    folder.mkdir(parents=True,exist_ok=False)
    context = _active_run.get()
    if context is not None:
        context["folder"] = folder
    return folder

def save(folder,name,value):
    folder=Path(folder)
    if Path(name).name!=name:raise ValueError('invalid_checkpoint_name')
    path=folder/name;temporary=folder/(name+'.tmp')
    if isinstance(value,str):data=value
    else:data=json.dumps(value,ensure_ascii=False,indent=2,default=str)+'\n'
    with temporary.open('w',encoding='utf-8',newline='\n') as stream:
        stream.write(data);stream.flush();os.fsync(stream.fileno())
    os.replace(temporary,path)
    return path
