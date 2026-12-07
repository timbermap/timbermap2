import os
import json
from google.cloud import tasks_v2
from dotenv import load_dotenv

load_dotenv()

def run_raster_ingest_job(job_id: str, image_id: str, gcs_path: str, filename: str, clerk_id: str = "",
                           target_resolution_m: float | None = None):
    """Actually starts the Cloud Run Job execution for raster ingest.
    No timeout limits — jobs run up to 24h. Called from the
    /internal/trigger-raster-ingest endpoint, never directly — see
    enqueue_raster_ingest for why it's gated behind a Cloud Tasks queue
    instead of being invoked straight from the upload-confirm request.

    target_resolution_m is set only when the client confirmed a downsample
    after /upload/check-size flagged the source as too large to convert at
    native resolution — see ingest_job.py's convert_to_cog. It only ever
    affects the generated COG/thumbnail/display artifacts; the original
    upload is stored as-is regardless."""
    try:
        from google.cloud import run_v2
        project = os.getenv("GCP_PROJECT", "timbermap-prod")
        region  = "us-central1"
        job_name = f"projects/{project}/locations/{region}/jobs/timbermap-raster-ingest"

        env = [
            run_v2.EnvVar(name="INGEST_JOB_ID",   value=job_id),
            run_v2.EnvVar(name="INGEST_IMAGE_ID", value=image_id),
            run_v2.EnvVar(name="INGEST_GCS_PATH", value=gcs_path),
            run_v2.EnvVar(name="INGEST_FILENAME", value=filename),
            run_v2.EnvVar(name="INGEST_CLERK_ID", value=clerk_id),
        ]
        if target_resolution_m:
            env.append(run_v2.EnvVar(name="INGEST_TARGET_RES_M", value=str(target_resolution_m)))

        client = run_v2.JobsClient()
        request = run_v2.RunJobRequest(
            name=job_name,
            overrides=run_v2.RunJobRequest.Overrides(
                container_overrides=[
                    run_v2.RunJobRequest.Overrides.ContainerOverride(env=env)
                ]
            ),
        )
        client.run_job(request=request)
        print(f"Triggered Cloud Run Job for raster ingest {job_id}")
    except Exception as e:
        print(f"Failed to trigger raster ingest job: {e}")


def enqueue_raster_ingest(job_id: str, image_id: str, gcs_path: str, filename: str, clerk_id: str = "",
                           target_resolution_m: float | None = None):
    """Queues a raster ingest via Cloud Tasks instead of calling
    run_raster_ingest_job directly — several huge orthomosaics uploaded at
    once used to all start their Cloud Run Job execution immediately and
    fight over the same ~16-32GB of ephemeral /tmp, occasionally getting
    OOM-killed mid-conversion. The raster-ingest-trigger queue's
    max-concurrent-dispatches caps how many ingests actually run at once;
    the rest wait here instead of colliding on worker resources. The task
    target is a near-instant endpoint that just calls run_raster_ingest_job
    — the ingest itself still runs on the Cloud Run Job as before, this
    only throttles how many get *started* concurrently."""
    try:
        client = tasks_v2.CloudTasksClient()
        project    = os.getenv("GCP_PROJECT", "timbermap-prod")
        region     = "us-central1"
        queue      = "raster-ingest-trigger"
        api_url    = os.getenv("API_PUBLIC_URL", "https://timbermap-api-tjrp7tcqaa-uc.a.run.app")
        internal_secret = os.getenv("CLEANUP_INTERNAL_SECRET", "")

        parent = client.queue_path(project, region, queue)

        payload = json.dumps({
            "job_id": job_id, "image_id": image_id,
            "gcs_path": gcs_path, "filename": filename, "clerk_id": clerk_id,
            "target_resolution_m": target_resolution_m,
        }).encode()

        task = {
            "http_request": {
                "http_method": tasks_v2.HttpMethod.POST,
                "url": f"{api_url}/internal/trigger-raster-ingest",
                "body": payload,
                "headers": {"Content-Type": "application/json", "x-internal-secret": internal_secret},
            }
        }

        client.create_task(parent=parent, task=task)
        print(f"Queued raster ingest {job_id} on raster-ingest-trigger")
    except Exception as e:
        print(f"Failed to queue raster ingest: {e}")
        # Fall back to triggering directly — better a possible resource
        # collision than a job stuck queued forever because the queue
        # itself (not yet created, misconfigured) rejected the task.
        run_raster_ingest_job(job_id, image_id, gcs_path, filename, clerk_id, target_resolution_m)

def enqueue_vector_ingest(job_id: str, vector_id: str, gcs_path: str, filename: str):
    try:
        client = tasks_v2.CloudTasksClient()
        project = os.getenv("GCP_PROJECT", "timbermap-prod")
        region = "us-central1"
        queue = "vector-ingest"
        worker_url = os.getenv("VECTOR_WORKER_URL", "http://localhost:8002")

        parent = client.queue_path(project, region, queue)

        payload = json.dumps({
            "job_id": job_id,
            "vector_id": vector_id,
            "gcs_path": gcs_path,
            "filename": filename,
        }).encode()

        task = {
            "http_request": {
                "http_method": tasks_v2.HttpMethod.POST,
                "url": f"{worker_url}/ingest",
                "body": payload,
                "headers": {"Content-Type": "application/json"},
                "oidc_token": {
                    "service_account_email": "timbermap-api@timbermap-prod.iam.gserviceaccount.com",
                    "audience": worker_url,
                },
            }
        }

        client.create_task(parent=parent, task=task)
        print(f"Enqueued vector ingest job {job_id}")
    except Exception as e:
        print(f"Failed to enqueue task: {e}")


def enqueue_raster_transform(job_id: str, image_id: str, target_epsg: str, target_resolution_m: float = None, clerk_id: str = ""):
    try:
        client = tasks_v2.CloudTasksClient()
        project = os.getenv("GCP_PROJECT", "timbermap-prod")
        region = "us-central1"
        queue = "raster-ingest"
        worker_url = os.getenv("RASTER_WORKER_URL", "http://localhost:8001")

        parent = client.queue_path(project, region, queue)

        payload = json.dumps({
            "job_id": job_id,
            "image_id": image_id,
            "target_epsg": target_epsg,
            "target_resolution_m": target_resolution_m,
            "clerk_id": clerk_id,
        }).encode()

        task = {
            "http_request": {
                "http_method": tasks_v2.HttpMethod.POST,
                "url": f"{worker_url}/transform",
                "body": payload,
                "headers": {"Content-Type": "application/json"},
                "oidc_token": {
                    "service_account_email": "timbermap-api@timbermap-prod.iam.gserviceaccount.com",
                    "audience": worker_url,
                },
            },
            # /transform now runs synchronously and can take a while on large
            # rasters — give Cloud Tasks the max allowed dispatch deadline
            # instead of its 10-minute default, so it doesn't consider the
            # call itself failed while the worker is still legitimately busy.
            "dispatch_deadline": {"seconds": 1800},
        }

        client.create_task(parent=parent, task=task)
        print(f"Enqueued raster transform job {job_id}")
    except Exception as e:
        print(f"Failed to enqueue raster transform: {e}")


def enqueue_vector_transform(job_id: str, vector_id: str, target_epsg: str):
    try:
        client = tasks_v2.CloudTasksClient()
        project = os.getenv("GCP_PROJECT", "timbermap-prod")
        region = "us-central1"
        queue = "vector-ingest"
        worker_url = os.getenv("VECTOR_WORKER_URL", "http://localhost:8002")

        parent = client.queue_path(project, region, queue)

        payload = json.dumps({
            "job_id": job_id,
            "vector_id": vector_id,
            "target_epsg": target_epsg,
        }).encode()

        task = {
            "http_request": {
                "http_method": tasks_v2.HttpMethod.POST,
                "url": f"{worker_url}/transform",
                "body": payload,
                "headers": {"Content-Type": "application/json"},
                "oidc_token": {
                    "service_account_email": "timbermap-api@timbermap-prod.iam.gserviceaccount.com",
                    "audience": worker_url,
                },
            }
        }

        client.create_task(parent=parent, task=task)
        print(f"Enqueued vector transform job {job_id}")
    except Exception as e:
        print(f"Failed to enqueue vector transform: {e}")


def enqueue_ml_job(job_id: str, model_id: str, image_id: str,
                   vector_id: str | None, params: dict):
    """
    Enqueues an ML inference job to the ml-inference Cloud Tasks queue.
    The ML Worker Cloud Run service picks it up and runs the appropriate pipeline.
    """
    try:
        client = tasks_v2.CloudTasksClient()
        project    = os.getenv("GCP_PROJECT", "timbermap-prod")
        region     = "us-central1"
        queue      = "ml-inference"
        worker_url = os.getenv("ML_WORKER_URL", "http://localhost:8003")

        parent = client.queue_path(project, region, queue)

        payload = json.dumps({
            "job_id":    job_id,
            "model_id":  model_id,
            "image_id":  image_id,
            "vector_id": vector_id,
            "params":    params or {},
        }).encode()

        task = {
            "http_request": {
                "http_method": tasks_v2.HttpMethod.POST,
                "url": f"{worker_url}/run",
                "body": payload,
                "headers": {"Content-Type": "application/json"},
                "oidc_token": {
                    "service_account_email": "timbermap-api@timbermap-prod.iam.gserviceaccount.com",
                    "audience": worker_url,
                },
            },
            # Automatic Stand Delineation's tiled U-Net inference (heavy
            # overlap by design — see stand_delineation_pipeline.py) can run
            # long on large rasters. 1800s is Cloud Tasks' own hard cap for
            # this field; the ml-worker's Cloud Run --timeout is 3600s, so
            # this is the binding constraint, not the worker itself.
            "dispatch_deadline": {"seconds": 1800},
        }

        client.create_task(parent=parent, task=task)
        print(f"Enqueued ML job {job_id} model={model_id}")
    except Exception as e:
        print(f"Failed to enqueue ML job: {e}")
        # Non-fatal — job is already in DB with status queued


def enqueue_ml_reprocess(job_id: str, model_id: str, image_id: str,
                         vector_id: str | None, params: dict, source_job_id: str):
    """Same as enqueue_ml_job, but hits /run-reprocess — re-runs only phase 2
    (detection) against source_job_id's already-generated probability
    raster instead of redoing phase 1's inference. See
    pipeline.run_pipeline_reuse_prob for why this exists."""
    try:
        client = tasks_v2.CloudTasksClient()
        project    = os.getenv("GCP_PROJECT", "timbermap-prod")
        region     = "us-central1"
        queue      = "ml-inference"
        worker_url = os.getenv("ML_WORKER_URL", "http://localhost:8003")

        parent = client.queue_path(project, region, queue)

        payload = json.dumps({
            "job_id":        job_id,
            "model_id":      model_id,
            "image_id":      image_id,
            "vector_id":     vector_id,
            "params":        params or {},
            "source_job_id": source_job_id,
        }).encode()

        task = {
            "http_request": {
                "http_method": tasks_v2.HttpMethod.POST,
                "url": f"{worker_url}/run-reprocess",
                "body": payload,
                "headers": {"Content-Type": "application/json"},
                "oidc_token": {
                    "service_account_email": "timbermap-api@timbermap-prod.iam.gserviceaccount.com",
                    "audience": worker_url,
                },
            },
            "dispatch_deadline": {"seconds": 1800},
        }

        client.create_task(parent=parent, task=task)
        print(f"Enqueued ML reprocess job {job_id} model={model_id} source={source_job_id}")
    except Exception as e:
        print(f"Failed to enqueue ML reprocess job: {e}")


RASTER_ANALYSIS_ENDPOINTS = {
    "landcover_segmentation": "/analyze/segment",
    "vegetation_gaps":        "/analyze/vegetation-gaps",
    "crop_rows":              "/analyze/crop-rows",
    "change_detection":       "/analyze/change-detection",
}


def enqueue_raster_analysis(job_id: str, model_id: str, image_id: str, params: dict,
                             clerk_id: str = "", pipeline_type: str = "", image_id_2: str = None):
    """
    Enqueues a raster analysis job to the raster worker. pipeline_type picks
    which /analyze/* endpoint handles it (see RASTER_ANALYSIS_ENDPOINTS) —
    defaults to /analyze/segment for callers that predate multi-model
    raster analysis. image_id_2 is only used by two-image models (e.g.
    change_detection).
    """
    try:
        client = tasks_v2.CloudTasksClient()
        project    = os.getenv("GCP_PROJECT", "timbermap-prod")
        region     = "us-central1"
        queue      = "raster-ingest"
        worker_url = os.getenv("RASTER_WORKER_URL", "http://localhost:8001")
        endpoint   = RASTER_ANALYSIS_ENDPOINTS.get(pipeline_type, "/analyze/segment")

        parent = client.queue_path(project, region, queue)

        payload_dict = {
            "job_id":    job_id,
            "image_id":  image_id,
            "params":    params or {},
            "clerk_id":  clerk_id,
        }
        if image_id_2:
            payload_dict["image_id_2"] = image_id_2
        payload = json.dumps(payload_dict).encode()

        task = {
            "http_request": {
                "http_method": tasks_v2.HttpMethod.POST,
                "url": f"{worker_url}{endpoint}",
                "body": payload,
                "headers": {"Content-Type": "application/json"},
                "oidc_token": {
                    "service_account_email": "timbermap-api@timbermap-prod.iam.gserviceaccount.com",
                    "audience": worker_url,
                },
            },
            # /analyze/segment runs synchronously and can take a while on
            # large rasters — same reasoning as enqueue_raster_transform.
            "dispatch_deadline": {"seconds": 1800},
        }

        client.create_task(parent=parent, task=task)
        print(f"Enqueued raster analysis job {job_id} model={model_id}")
    except Exception as e:
        print(f"Failed to enqueue raster analysis job: {e}")



def enqueue_annotation_task(endpoint: str, payload: dict, timeout_s: int = 600):
    """Anotación (etapa 2): encola en el raster-worker (cola raster-ingest)
    el recorte de una muestra (/annotation/sample) o el armado de una
    descarga de ronda (/annotation/export). Lanza excepción si no se pudo."""
    client = tasks_v2.CloudTasksClient()
    project = os.getenv("GCP_PROJECT", "timbermap-prod")
    worker_url = os.getenv("RASTER_WORKER_URL", "http://localhost:8001")
    parent = client.queue_path(project, "us-central1", "raster-ingest")
    task = {
        "http_request": {
            "http_method": tasks_v2.HttpMethod.POST,
            "url": f"{worker_url}{endpoint}",
            "body": json.dumps(payload).encode(),
            "headers": {"Content-Type": "application/json"},
            "oidc_token": {
                "service_account_email": "timbermap-api@timbermap-prod.iam.gserviceaccount.com",
                "audience": worker_url,
            },
        },
        "dispatch_deadline": {"seconds": timeout_s},
    }
    return client.create_task(request={"parent": parent, "task": task})
