from flask import Flask, request, render_template, send_file, redirect, url_for, flash
from pathlib import Path
import uuid
import shutil
import os

import subtitulos_core as core

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "dev-only-change-me")

# opcional: límite de subida (ej 500MB)
app.config["MAX_CONTENT_LENGTH"] = 500 * 1024 * 1024

UPLOADS = Path("uploads")
ZIPS = Path("zips")
UPLOADS.mkdir(exist_ok=True)
ZIPS.mkdir(exist_ok=True)

@app.get("/")
def index():
    return render_template("index.html")

@app.post("/run")
def run_job():
    job_id = str(uuid.uuid4())[:8]
    orig_language = (request.form.get("orig_language") or "").strip().lower() or None
    yt_url = (request.form.get("youtube_url") or "").strip()

    workdir_to_cleanup = None

    try:
        # Caso YouTube
        if yt_url:
            result, workdir = core.run_job_youtube(yt_url, orig_language=orig_language)
            workdir_to_cleanup = workdir
        else:
            # Caso archivo subido
            f = request.files.get("file")
            if not f or f.filename == "":
                flash("Sube un archivo o pega un enlace de YouTube.")
                return redirect(url_for("index"))

            save_path = UPLOADS / f"{job_id}_{Path(f.filename).name}"
            f.save(save_path)

            result = core.run_job_local_file(save_path, orig_language=orig_language)
            workdir_to_cleanup = result.get("workdir")

        zip_path = ZIPS / f"{result['base_name']}_{job_id}.zip"
        core.make_zip_from_outputs(result["base_name"], result["output_files"], zip_path)

        # Limpieza (muy recomendable)
        if workdir_to_cleanup:
            shutil.rmtree(workdir_to_cleanup, ignore_errors=True)

        return send_file(zip_path, as_attachment=True)

    except Exception as e:
        if workdir_to_cleanup:
            shutil.rmtree(workdir_to_cleanup, ignore_errors=True)
        flash(f"Error: {e}")
        return redirect(url_for("index"))
