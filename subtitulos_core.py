from openai import OpenAI
from pathlib import Path
import subprocess
import re
import time
import shutil
import zipfile
import uuid

# =========================
# CONFIG
# =========================

client = OpenAI()

# whisper-1 limita por request (recomendación práctica ~25MB)
MAX_BYTES_PER_CHUNK = 24 * 1024 * 1024  # 24MB margen
CHUNK_SECONDS = 600  # 10 min

OUTPUT_DIRNAME = "salida"

# De momento, web = traducir solo a inglés (luego ampliamos)
TARGET_LANGS = {
    "en": "inglés",
}

# GLOSARIO (solo correcciones útiles; NO metas pares tipo "afición": "afición")
FOOTBALL_GLOSSARY = {
    # Lamine Yamal
    "la mena mall": "Lamine Yamal",
    "lamena mall": "Lamine Yamal",
    "lamina mall": "Lamine Yamal",
    "lamina mal": "Lamine Yamal",
    "la mina yamal": "Lamine Yamal",
    "la mina jamal": "Lamine Yamal",
    "la mina yama": "Lamine Yamal",
    "lamine yamal": "Lamine Yamal",

    # Entrenadores / nombres
    "xabi alonzo": "Xabi Alonso",
    "xabialonso": "Xabi Alonso",

    "carlo anceloti": "Carlo Ancelotti",
    "anceloti": "Ancelotti",

    # Jugadores
    "robert levandowski": "Robert Lewandowski",
    "levandovski": "Lewandowski",
    "levandowsky": "Lewandowski",
    "levandoski": "Lewandowski",

    "vinicius junior": "Vinícius Júnior",
    "vinicius jr": "Vinícius Júnior",
    "vinicius": "Vinícius",

    "joao felix": "João Félix",
    "joao félix": "João Félix",
    "joao cancelo": "João Cancelo",

    "bellingam": "Bellingham",
    "belingham": "Bellingham",
    "belingam": "Bellingham",
    "jud bellingham": "Jude Bellingham",
    "jude belingham": "Jude Bellingham",

    # Clubes / competiciones
    "fc barcelona": "FC Barcelona",
    "real madrid": "Real Madrid",
    "atletico de madrid": "Atlético de Madrid",
    "atlético de madrid": "Atlético de Madrid",
    "athletic bilbao": "Athletic Club",
    "athletic de bilbao": "Athletic Club",

    "laliga": "LaLiga",
    "la liga": "LaLiga",
    "copa del rey": "Copa del Rey",
    "supercopa de españa": "Supercopa de España",
    "champions league": "Champions League",
    "uefa champions league": "UEFA Champions League",
    "europa league": "Europa League",
    "conference league": "Conference League",

    # Términos típicos
    "off side": "offside",
    "prorroga": "prórroga",
    "posesion": "posesión",
    "balon de oro": "Balón de Oro",
}

# =========================
# HELPERS
# =========================

def _ensure_bin_exists(bin_name: str) -> None:
    try:
        subprocess.run([bin_name, "-version"], capture_output=True, text=True)
    except FileNotFoundError:
        raise RuntimeError(f"No encuentro '{bin_name}' en PATH. Instálalo y reinicia terminal.")

def _safe_slug(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "_", name).strip("_") or "video"

def _make_workdir() -> Path:
    work_root = Path("work")
    work_root.mkdir(exist_ok=True)
    d = work_root / f"job_{uuid.uuid4().hex[:10]}"
    d.mkdir(parents=True, exist_ok=True)
    return d

def _add_offset_to_timestamp(ts: str, offset_seconds: float) -> str:
    h, m, rest = ts.split(":")
    s, ms = rest.split(",")

    total_ms = ((int(h) * 3600 + int(m) * 60 + int(s)) * 1000 + int(ms))
    total_ms += int(offset_seconds * 1000)
    if total_ms < 0:
        total_ms = 0

    new_s, new_ms = divmod(total_ms, 1000)
    new_m, new_s = divmod(new_s, 60)
    new_h, new_m = divmod(new_m, 60)
    return f"{new_h:02}:{new_m:02}:{new_s:02},{new_ms:03}"

def shift_srt_timestamps(srt_text: str, offset_seconds: float) -> str:
    pattern = re.compile(r"(\d{2}:\d{2}:\d{2},\d{3}) --> (\d{2}:\d{2}:\d{2},\d{3})")

    def repl(match):
        start = match.group(1)
        end = match.group(2)
        return f"{_add_offset_to_timestamp(start, offset_seconds)} --> {_add_offset_to_timestamp(end, offset_seconds)}"

    return pattern.sub(repl, srt_text)

def renumber_srt(srt_text: str) -> str:
    blocks = [b for b in srt_text.strip().split("\n\n") if b.strip()]
    out = []
    counter = 1
    for block in blocks:
        lines = block.splitlines()
        if not lines:
            continue
        if lines[0].strip().isdigit():
            lines[0] = str(counter)
        else:
            lines.insert(0, str(counter))
        out.append("\n".join(lines))
        counter += 1
    return "\n\n".join(out) + "\n"

def apply_football_glossary(srt_text: str) -> str:
    text = srt_text
    for wrong, correct in FOOTBALL_GLOSSARY.items():
        pat = re.compile(rf"\b{re.escape(wrong)}\b", flags=re.IGNORECASE)
        text = pat.sub(correct, text)
    return text

def _split_audio_if_large(input_path: Path, workdir: Path):
    """
    Devuelve lista[(chunk_path, offset_seconds)].
    Si no hace falta, devuelve [(input_path, 0.0)].
    """
    size_bytes = input_path.stat().st_size
    if size_bytes <= MAX_BYTES_PER_CHUNK:
        return [(input_path, 0.0)]

    chunks_dir = workdir / "chunks"
    chunks_dir.mkdir(exist_ok=True)
    pattern = chunks_dir / "chunk_%03d.mp3"

    cmd = [
        "ffmpeg",
        "-y",
        "-i", str(input_path),
        "-vn",
        "-acodec", "libmp3lame",
        "-ar", "16000",
        "-ac", "1",
        "-f", "segment",
        "-segment_time", str(CHUNK_SECONDS),
        str(pattern),
    ]
    subprocess.run(cmd, check=True)

    chunks = []
    idx = 0
    while True:
        p = chunks_dir / f"chunk_{idx:03}.mp3"
        if not p.exists():
            break
        chunks.append((p, float(idx * CHUNK_SECONDS)))
        idx += 1

    if not chunks:
        raise RuntimeError("ffmpeg no generó chunks.")
    return chunks

def transcribe_to_srt(audio_path: Path, orig_language: str | None = None) -> str:
    """
    whisper-1 soporta response_format='srt'
    """
    with audio_path.open("rb") as f:
        kwargs = {
            "model": "whisper-1",
            "file": f,
            "response_format": "srt",
        }
        if orig_language:
            kwargs["language"] = orig_language
        resp = client.audio.transcriptions.create(**kwargs)
    return str(resp)

def translate_srt_to_lang(srt_text: str, lang_code: str, lang_name: str) -> str:
    protected = ", ".join(sorted(set(FOOTBALL_GLOSSARY.values())))

    system_prompt = (
        "Eres un traductor profesional de subtítulos.\n"
        "Recibirás un archivo en formato SRT.\n"
        "Debes traducir SOLO las líneas habladas al idioma indicado, manteniendo EXACTAMENTE:\n"
        "- numeración\n"
        "- timestamps\n"
        "- saltos de línea\n"
        "Devuelve únicamente el SRT final.\n"
        f"NO traduzcas ni modifiques estos nombres propios: {protected}."
    )

    r = client.chat.completions.create(
        model="gpt-4.1-mini",
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"Traduce este SRT al {lang_name}:\n\n{srt_text}"},
        ],
    )
    return r.choices[0].message.content

def save_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.strip() + "\n", encoding="utf-8")

def make_zip_from_outputs(base_name: str, output_files: list[Path], zip_path: Path) -> Path:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for p in output_files:
            z.write(p, arcname=p.name)
    return zip_path

def log_run(workdir: Path, input_label: str, elapsed_seconds: float) -> None:
    """
    Log SOLO: qué se procesó + cuánto tardó.
    (Nada de precios)
    """
    log_path = workdir / "run_report.txt"
    lines = [
        "SUBTITULADOR PRO - REPORTE",
        "---------------------------",
        f"Entrada: {input_label}",
        f"Tiempo total: {elapsed_seconds:.2f} s",
        "",
    ]
    save_text(log_path, "\n".join(lines))

# =========================
# PIPELINES (para Flask)
# =========================

def run_job_local_file(
    file_path: Path,
    orig_language: str | None = None,
    apply_glossary: bool = True,
    workdir: Path | None = None,
):
    """
    Procesa un archivo local (mp3/mp4/wav...).
    Devuelve: dict con base_name, output_files, workdir
    """
    _ensure_bin_exists("ffmpeg")

    workdir = workdir or _make_workdir()
    start = time.time()

    src = Path(file_path)
    base_name = _safe_slug(src.stem)

    # Copiamos el input al workdir (evita líos con rutas y permisos)
    local_input = workdir / f"input_{src.name}"
    if src.resolve() != local_input.resolve():
        shutil.copy2(src, local_input)

    # split si hace falta
    chunks = _split_audio_if_large(local_input, workdir)

    # transcribe chunks + juntar
    srt_pieces = []
    for chunk_path, offset in chunks:
        srt_chunk = transcribe_to_srt(chunk_path, orig_language=orig_language)
        srt_pieces.append(shift_srt_timestamps(srt_chunk, offset))

    full_srt = renumber_srt("\n\n".join(srt_pieces))
    if apply_glossary:
        full_srt = apply_football_glossary(full_srt)

    out_dir = workdir / OUTPUT_DIRNAME
    out_dir.mkdir(exist_ok=True)

    # original
    original_path = out_dir / f"{base_name}.original.srt"
    save_text(original_path, full_srt)

    output_files = [original_path]

    # translations (ahora solo EN)
    for code, name in TARGET_LANGS.items():
        translated = translate_srt_to_lang(full_srt, code, name)
        p = out_dir / f"{base_name}.{code}.srt"
        save_text(p, translated)
        output_files.append(p)

    elapsed = time.time() - start
    log_run(workdir, input_label=str(src), elapsed_seconds=elapsed)
    output_files.append(workdir / "run_report.txt")

    return {
        "base_name": base_name,
        "output_files": output_files,
        "workdir": workdir,
    }

def run_job_youtube(youtube_url: str, orig_language: str | None = None, apply_glossary: bool = True):
    """
    Descarga audio de YouTube dentro del workdir y procesa.
    Devuelve: (result_dict, workdir)
    """
    _ensure_bin_exists("ffmpeg")
    _ensure_bin_exists("yt-dlp")

    workdir = _make_workdir()
    dl_dir = workdir / "downloads"
    dl_dir.mkdir(exist_ok=True)

    out_tpl = dl_dir / "input_audio.%(ext)s"

    cmd = [
        "yt-dlp",
        "-x",
        "--audio-format", "mp3",
        "--force-overwrites",
        "-o", str(out_tpl),
        youtube_url,
    ]
    subprocess.run(cmd, check=True)

    audio_path = dl_dir / "input_audio.mp3"
    if not audio_path.exists():
        raise RuntimeError("yt-dlp no generó input_audio.mp3")

    # IMPORTANTE: reutilizamos el MISMO workdir
    result = run_job_local_file(
        audio_path,
        orig_language=orig_language,
        apply_glossary=apply_glossary,
        workdir=workdir,
    )

    # Reescribimos reporte para que diga el link (no el path local)
    # (el tiempo ya lo calculó run_job_local_file)
    report_path = workdir / "run_report.txt"
    report_txt = report_path.read_text(encoding="utf-8", errors="ignore")
    elapsed_line = next((l for l in report_txt.splitlines() if l.startswith("Tiempo total:")), "Tiempo total: N/D")
    elapsed_val = elapsed_line.split(":", 1)[1].strip() if ":" in elapsed_line else "N/D"

    save_text(
        report_path,
        "\n".join([
            "SUBTITULADOR PRO - REPORTE",
            "---------------------------",
            f"Entrada: {youtube_url}",
            f"Tiempo total: {elapsed_val}",
            "",
        ])
    )

    # Asegurar que el report está incluido
    if report_path not in result["output_files"]:
        result["output_files"].append(report_path)

    return result, workdir
