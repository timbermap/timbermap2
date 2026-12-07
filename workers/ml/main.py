import os
import logging
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from typing import Optional

from pipeline import run_pipeline, run_pipeline_reuse_prob
from db import update_job_status, get_job_status, fail_stale_running_jobs

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

app = FastAPI(title="Timbermap ML Worker", version="1.0.0")


class RunRequest(BaseModel):
    job_id: str
    model_id: str
    image_id: str
    vector_id: Optional[str] = None
    params: Optional[dict] = None


class ReprocessRequest(RunRequest):
    source_job_id: str


@app.get("/health")
def health():
    return {"status": "ok", "service": "timbermap-ml-worker"}


@app.post("/run")
async def run(req: RunRequest):
    """
    Called by Cloud Tasks. Runs the full ML pipeline for a job.
    Always returns 200 — errors are written to the job record in DB.
    Cloud Tasks retries on non-2xx, so we catch everything here.

    Large images can take longer to process than Cloud Tasks' own
    dispatch_deadline (hard-capped at 1800s — see enqueue_ml_job in
    apps/api/tasks.py). When that happens Cloud Tasks assumes the dispatch
    failed and retries the *same* task while the original is still running;
    since this worker is concurrency=1, the retry gets rejected until the
    original finishes, then lands here again — reprocessing an already-done
    job from scratch. Short-circuit on a terminal status to make retries
    idempotent instead of wasting a full duplicate run.

    Also sweeps any *other* job left stuck in "running" past a generous
    threshold — e.g. the worker crashed or was redeployed mid-job with no
    chance to write its own failure — so it gets a real, visible reason
    instead of spinning forever in the dashboard.
    """
    fail_stale_running_jobs()

    existing_status = get_job_status(req.job_id)
    if existing_status in ("done", "failed", "cancelled"):
        log.info("Job %s already %s — skipping duplicate dispatch", req.job_id, existing_status)
        return {"status": existing_status, "job_id": req.job_id}

    log.info("Starting job %s model=%s image=%s", req.job_id, req.model_id, req.image_id)
    try:
        await run_pipeline(
            job_id=req.job_id,
            model_id=req.model_id,
            image_id=req.image_id,
            vector_id=req.vector_id,
            params=req.params or {},
        )
        log.info("Job %s completed successfully", req.job_id)
        return {"status": "done", "job_id": req.job_id}
    except Exception as e:
        log.error("Job %s failed: %s", req.job_id, e, exc_info=True)
        try:
            update_job_status(req.job_id, "failed", str(e))
        except Exception as db_err:
            log.error("Failed to update job status: %s", db_err)
        # Return 200 so Cloud Tasks doesn't retry — the error is in the DB
        return {"status": "failed", "job_id": req.job_id, "error": str(e)}


@app.post("/run-reprocess")
async def run_reprocess(req: ReprocessRequest):
    """Same idempotency/retry handling as /run, but only re-runs phase 2
    against source_job_id's already-generated probability raster — see
    pipeline.run_pipeline_reuse_prob."""
    fail_stale_running_jobs()

    existing_status = get_job_status(req.job_id)
    if existing_status in ("done", "failed", "cancelled"):
        log.info("Job %s already %s — skipping duplicate dispatch", req.job_id, existing_status)
        return {"status": existing_status, "job_id": req.job_id}

    log.info("Starting reprocess job %s model=%s image=%s source=%s",
              req.job_id, req.model_id, req.image_id, req.source_job_id)
    try:
        await run_pipeline_reuse_prob(
            job_id=req.job_id,
            model_id=req.model_id,
            image_id=req.image_id,
            vector_id=req.vector_id,
            params=req.params or {},
            source_job_id=req.source_job_id,
        )
        log.info("Reprocess job %s completed successfully", req.job_id)
        return {"status": "done", "job_id": req.job_id}
    except Exception as e:
        log.error("Reprocess job %s failed: %s", req.job_id, e, exc_info=True)
        try:
            update_job_status(req.job_id, "failed", str(e))
        except Exception as db_err:
            log.error("Failed to update job status: %s", db_err)
        return {"status": "failed", "job_id": req.job_id, "error": str(e)}
