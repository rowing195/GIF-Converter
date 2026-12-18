"""Compare GIF Converter's output before and after a dependency upgrade (Pillow 12 -> 13).

The same generated test images go through every backend feature that touches Pillow,
once with the base branch's code and requirements and once with the upgrade branch's.
Outputs are then compared pixel by pixel.

Quick start on Windows (cmd), from the repo root, with Python 3.12+ and git on PATH:

    git fetch origin
    python tests\\compare_pillow_upgrade.py

That one command:
  1. checks out main and fix/security-deps-2026-12 into %TEMP%\\pillow-compare-gif (git worktree),
  2. makes a venv for each and runs pip install -r requirements.txt,
  3. generates the test images (nothing large is stored in the repo),
  4. runs every feature on both sides and writes report.md next to them.

Other options: --base / --head pick the refs, --workdir picks the folder,
--rembg-model picks the AI background-removal model (default u2netp, ~4.7 MB download;
the app's default u2net is ~176 MB), --skip-rembg skips background removal.

Pieces can also be run alone:
    python compare_pillow_upgrade.py gen   INPUT_DIR
    <venv python> compare_pillow_upgrade.py run --app REPO_DIR --inputs INPUT_DIR --out OUT_DIR
    python compare_pillow_upgrade.py compare OUT_A OUT_B --report report.md
"""
import argparse
import asyncio
import base64
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve()

# Pixel differences above these mean the output changed. Everything except AI background
# removal is deterministic, so any difference there counts. rembg runs a neural network
# (and its own version changes on the upgrade branch too), so tiny alpha drift is normal.
REMBG_MEAN_DIFF_LIMIT = 1.0      # mean absolute difference per channel, 0-255 scale
REMBG_CHANGED_PIXELS_LIMIT = 0.01  # share of pixels that may differ at all


# --------------------------------------------------------------------------- gen
def gen(out_dir: Path, sample_gif: Path = None):
    import numpy as np
    from PIL import Image

    out_dir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(1234)

    def gradient(w, h):
        x = np.linspace(0, 255, w)[None, :].repeat(h, 0)
        y = np.linspace(0, 255, h)[:, None].repeat(w, 1)
        return np.stack([x, y, 255 - x * 0.5 - y * 0.5], -1).astype(np.uint8)

    def photo(w, h):
        base = gradient(w, h).astype(np.int16)
        noise = rng.integers(-40, 40, (h, w, 3))
        yy, xx = np.mgrid[0:h, 0:w]
        circle = ((xx - w * 0.4) ** 2 + (yy - h * 0.5) ** 2) < (min(w, h) * 0.3) ** 2
        base[circle] = [220, 80, 40]
        return np.clip(base + noise, 0, 255).astype(np.uint8)

    def sprite_rgba(w, h, shift=0):
        a = np.zeros((h, w, 4), np.uint8)
        yy, xx = np.mgrid[0:h, 0:w]
        d = np.sqrt((xx - w / 2 - shift) ** 2 + (yy - h / 2) ** 2)
        r = min(w, h) * 0.35
        a[..., 0] = 30 + shift * 10 % 200
        a[..., 1] = 160
        a[..., 2] = 220
        a[..., 3] = np.clip((r - d) * 40, 0, 255).astype(np.uint8)  # soft edge
        a[(d < r * 0.3)] = [0, 0, 0, 255]  # black core, like an outline colour
        return a

    files = {}

    def save(name, img, **kw):
        img.save(out_dir / name, **kw)
        files[name] = img.mode

    save("rgb_gradient.png", Image.fromarray(gradient(640, 480)))
    rgba = Image.fromarray(sprite_rgba(320, 240))
    save("rgba_soft_alpha.png", rgba)
    save("gray.png", Image.fromarray(photo(300, 200)).convert("L"))
    save("gray_alpha.png", Image.fromarray(sprite_rgba(200, 200)).convert("LA"))
    pal = Image.fromarray(photo(200, 150)).quantize(64)
    pal.info["transparency"] = 0
    save("palette_transparent.png", pal, transparency=0)
    save("png16.png", Image.fromarray((gradient(256, 128)[..., 0].astype(np.uint16) * 257)))
    save("tiny_1x1.png", Image.new("RGBA", (1, 1), (255, 0, 0, 128)))
    save("tiny_3x2.png", Image.fromarray(photo(3, 2)))
    save("large_3000x2000.jpg", Image.fromarray(photo(3000, 2000)), quality=90)
    save("photo.jpg", Image.fromarray(photo(800, 600)), quality=90)
    save("photo_progressive.jpg", Image.fromarray(photo(640, 480)), quality=85, progressive=True)
    save("gray.jpg", Image.fromarray(photo(400, 300)).convert("L"), quality=90)
    save("cmyk.jpg", Image.fromarray(photo(400, 300)).convert("CMYK"), quality=90)
    for orient in (3, 6, 8):
        exif = Image.Exif()
        exif[0x0112] = orient
        save(f"exif_orientation_{orient}.jpg", Image.fromarray(photo(320, 200)), quality=90, exif=exif)
    save("bmp24.bmp", Image.fromarray(photo(300, 200)))
    save("bmp32_alpha.bmp", Image.fromarray(sprite_rgba(160, 120)))
    save("bmp8_palette.bmp", Image.fromarray(photo(200, 100)).quantize(200))
    save("still_lossy.webp", Image.fromarray(photo(400, 300)), quality=80)
    save("still_lossless_alpha.webp", rgba, lossless=True)
    save("tiff_rgb.tif", Image.fromarray(photo(300, 200)))

    frames = [Image.fromarray(sprite_rgba(96, 96, shift=s)) for s in range(-15, 16, 5)]
    save("anim_transparent.gif", frames[0], save_all=True, append_images=frames[1:],
         duration=[80, 120, 40, 200, 100, 0, 60], loop=0, disposal=2)
    opaque = [Image.fromarray(photo(120, 90)) for _ in range(5)]
    save("anim_opaque.gif", opaque[0], save_all=True, append_images=opaque[1:], duration=100, loop=3)
    save("anim_alpha.webp", frames[0], save_all=True, append_images=frames[1:],
         duration=[80, 120, 40, 200, 100, 70, 60], loop=0, lossless=True)
    save("anim_lossy.webp", opaque[0], save_all=True, append_images=opaque[1:], duration=90, quality=70)
    save("single_frame.gif", Image.fromarray(photo(100, 80)))

    # Sprite sheets for panel detection and slicing
    sheet = Image.new("RGB", (4 * 110 + 10, 2 * 130 + 10), "white")
    for i in range(8):
        r, c = divmod(i, 4)
        x, y = 10 + c * 110, 10 + r * 130
        panel = Image.new("RGB", (100, 120), (240, 240, 240))
        sp = Image.fromarray(sprite_rgba(60, 60 + i * 5, shift=i - 4))
        panel.paste(sp, (20, 120 - sp.height - 2), sp)
        sheet.paste(panel, (x, y))
        sheet.paste(Image.new("RGB", (100, 2), (20, 20, 20)), (x, y))  # outline top
    save("sheet_panels.png", sheet)
    tsheet = Image.new("RGBA", (5 * 90, 100), (0, 0, 0, 0))
    for i in range(5):
        sp = Image.fromarray(sprite_rgba(70, 80, shift=i - 2))
        tsheet.paste(sp, (10 + i * 90, 10), sp)
        tsheet.paste(Image.new("RGBA", (6, 6), (255, 255, 0, 255)), (72 + i * 90, 8))  # small detached piece
    save("sheet_transparent.png", tsheet)

    # Fixed RGBA frame sets fed straight into the exporters
    fdir = out_dir / "frames_alpha"
    fdir.mkdir(exist_ok=True)
    for i, f in enumerate(frames):
        f.save(fdir / f"{i:02d}.png")
    fdir = out_dir / "frames_opaque"
    fdir.mkdir(exist_ok=True)
    for i, f in enumerate(opaque):
        f.convert("RGBA").save(fdir / f"{i:02d}.png")

    (out_dir / "not_an_image.png").write_bytes(b"this is plain text, not a picture\n" * 10)
    data = (out_dir / "photo.jpg").read_bytes()
    (out_dir / "truncated.jpg").write_bytes(data[: len(data) // 2])
    if sample_gif and sample_gif.exists():
        shutil.copy(sample_gif, out_dir / "repo_sample.gif")
    print(f"Generated {len(list(out_dir.glob('*.*')))} test files in {out_dir}")


# --------------------------------------------------------------------------- run
def data_url(path: Path) -> str:
    return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode()


def save_data_url(url: str, path: Path):
    path.write_bytes(base64.b64decode(url.split(",", 1)[1]))


def run(app_dir: Path, inputs: Path, out: Path, rembg_model: str, skip_rembg: bool):
    sys.path.insert(0, str(app_dir))
    os.chdir(app_dir)  # app.py mounts ./static
    import PIL
    import app as gif_app
    from starlette.datastructures import UploadFile

    out.mkdir(parents=True, exist_ok=True)
    results = {"pillow": PIL.__version__, "cases": {}}
    try:
        from importlib.metadata import version
        results["rembg"] = version("rembg")
    except Exception:
        results["rembg"] = None

    def case(name, fn):
        t = time.time()
        try:
            meta = fn() or {}
            results["cases"][name] = {"ok": True, "meta": meta}
        except Exception as e:
            detail = getattr(e, "detail", None)
            results["cases"][name] = {"ok": False, "error": f"{type(e).__name__}: {detail or e}",
                                      "trace": traceback.format_exc()[-600:]}
        results["cases"][name]["seconds"] = round(time.time() - t, 2)

    loop = asyncio.new_event_loop()
    call = loop.run_until_complete

    # 1. Decompose: every uploaded file -> frames
    uploads = sorted(p for p in inputs.iterdir() if p.is_file())
    for p in uploads:
        def decompose(p=p):
            uf = UploadFile(file=io.BytesIO(p.read_bytes()), filename=p.name)
            res = call(gif_app.decompose_gif(uf))
            d = out / "decompose" / p.name
            d.mkdir(parents=True, exist_ok=True)
            for f in res["frames"]:
                save_data_url(f["image"], d / f"{f['index']:03d}.png")
            return {k: res[k] for k in ("is_animated", "total_frames", "width", "height")} | {
                "durations": [f["duration"] for f in res["frames"]],
                "frame_sizes": [[f["width"], f["height"]] for f in res["frames"]]}
        case(f"decompose/{p.name}", decompose)

    frame_sets = {n: sorted((inputs / n).glob("*.png")) for n in ("frames_alpha", "frames_opaque")}

    def items(paths, dur=100):
        return [gif_app.FrameItem(index=i, duration=dur + i * 10, image=data_url(p)) for i, p in enumerate(paths)]

    # 2. Synthesize GIF / WebP / sprite sheet
    variants = {
        "default": {},
        "fps12_loop2": {"gif_options": {"fps_override": 12, "loop": 2}, "webp_options": {"fps_override": 12, "loop": 2}},
        "webp_lossy_q60": {"webp_options": {"lossless": False, "quality": 60}},
        "sheet_white_3cols": {"spritesheet_options": {"columns": 3, "padding": 4, "transparent_bg": False}},
    }
    for set_name, paths in frame_sets.items():
        for vname, opts in variants.items():
            def synth(paths=paths, opts=opts, key=f"{set_name}/{vname}"):
                req = gif_app.SynthesizeRequest(frames=items(paths), export_types=["gif", "webp", "spritesheet"], **opts)
                res = call(gif_app.synthesize(req))
                d = out / "synthesize" / key
                d.mkdir(parents=True, exist_ok=True)
                save_data_url(res["gif"]["data_url"], d / "out.gif")
                save_data_url(res["webp"]["data_url"], d / "out.webp")
                save_data_url(res["spritesheet"]["data_url"], d / "sheet.png")
                return {"spritesheet": {k: v for k, v in res["spritesheet"].items() if k != "data_url"}}
            case(f"synthesize/{set_name}/{vname}", synth)
    # Legacy export_type path and a single frame
    case("synthesize/legacy_both_single_frame", lambda: _synth_legacy(gif_app, call, items(frame_sets["frames_alpha"][:1]), out))

    # 3. Panel detection, slicing, content boxes
    for sheet in ("sheet_panels.png", "sheet_transparent.png", "rgba_soft_alpha.png", "photo.jpg"):
        def panels(sheet=sheet):
            res = call(gif_app.detect_panels_endpoint(gif_app.SheetRequest(image=data_url(inputs / sheet))))
            return {"panels": res["panels"]}
        case(f"detect_panels/{sheet}", panels)
    fixed = {"sheet_panels.png": [(10 + c * 110, 10 + r * 130, 100, 120) for r in range(2) for c in range(4)],
             "sheet_transparent.png": [(i * 90, 0, 90 - i * 5, 100) for i in range(5)]}
    for sheet, boxes in fixed.items():
        def slice_(sheet=sheet, boxes=boxes):
            req = gif_app.SliceRequest(image=data_url(inputs / sheet), duration=90,
                                       panels=[gif_app.Panel(x=x, y=y, w=w, h=h) for x, y, w, h in boxes])
            res = call(gif_app.slice_sheet(req))
            d = out / "slice" / Path(sheet).stem
            d.mkdir(parents=True, exist_ok=True)
            for f in res["frames"]:
                save_data_url(f["image"], d / f"{f['index']:03d}.png")
            return {"width": res["width"], "height": res["height"]}
        case(f"slice_sheet/{sheet}", slice_)
    def boxes():
        imgs = [data_url(p) for p in frame_sets["frames_opaque"] + frame_sets["frames_alpha"]]
        return call(gif_app.content_boxes(gif_app.ImagesRequest(images=imgs)))
    case("content_boxes/all_frames", boxes)

    # 4. AI background removal
    if not skip_rembg:
        for name in ("photo.jpg", "rgba_soft_alpha.png", "tiny_3x2.png"):
            for cutoff in (0, 10):
                def rembg(name=name, cutoff=cutoff):
                    req = gif_app.RembgRequest(frames=items([inputs / name]), model=rembg_model, alpha_cutoff=cutoff)
                    res = call(gif_app.u2net_rembg(req))
                    if res["failed_count"]:
                        raise RuntimeError(res["frames"][0].get("error"))
                    d = out / "rembg"
                    d.mkdir(parents=True, exist_ok=True)
                    save_data_url(res["frames"][0]["image"], d / f"{Path(name).stem}_cut{cutoff}.png")
                    return {"failed_count": res["failed_count"]}
                case(f"rembg/{rembg_model}/{name}/cutoff{cutoff}", rembg)

    (out / "results.json").write_text(json.dumps(results, indent=1, ensure_ascii=False), encoding="utf-8")
    bad = sum(not c["ok"] for c in results["cases"].values())
    print(f"Pillow {results['pillow']}: {len(results['cases'])} cases, {bad} raised an error -> {out}")


def _synth_legacy(gif_app, call, frames, out):
    res = call(gif_app.synthesize(gif_app.SynthesizeRequest(frames=frames, export_type="both")))
    d = out / "synthesize" / "legacy_both_single_frame"
    d.mkdir(parents=True, exist_ok=True)
    save_data_url(res["gif"]["data_url"], d / "out.gif")
    save_data_url(res["spritesheet"]["data_url"], d / "sheet.png")
    return {"keys": sorted(res)}


# --------------------------------------------------------------------------- compare
def load_frames(path: Path):
    """Decode every frame to RGBA, with per-frame duration, using one Pillow for both sides."""
    from PIL import Image, ImageSequence
    with Image.open(path) as im:
        info = {"format": im.format, "mode": im.mode, "size": im.size,
                "n_frames": getattr(im, "n_frames", 1), "loop": im.info.get("loop")}
        frames, durations = [], []
        for f in ImageSequence.Iterator(im):
            frames.append(f.convert("RGBA"))
            durations.append(f.info.get("duration"))
    info["durations"] = durations
    return info, frames


def pixel_diff(a, b):
    import numpy as np
    if a.size != b.size:
        return {"size_a": a.size, "size_b": b.size}
    x = np.asarray(a, dtype=np.int16)
    y = np.asarray(b, dtype=np.int16)
    d = np.abs(x - y)
    changed = (d.max(axis=-1) > 0).mean()
    return {"max": int(d.max()), "mean": float(d.mean()), "changed_pixels": float(changed)}


def compare_image_file(pa: Path, pb: Path):
    if pa.read_bytes() == pb.read_bytes():
        return None, "identical bytes"
    ia, fa = load_frames(pa)
    ib, fb = load_frames(pb)
    problems = []
    for k in ("format", "mode", "size", "n_frames", "loop", "durations"):
        if ia[k] != ib[k]:
            problems.append(f"{k}: {ia[k]} -> {ib[k]}")
    worst = {"max": 0, "mean": 0.0, "changed_pixels": 0.0}
    for x, y in zip(fa, fb):
        d = pixel_diff(x, y)
        if "size_a" in d:
            problems.append(f"frame size {d['size_a']} -> {d['size_b']}")
            break
        for k in worst:
            worst[k] = max(worst[k], d[k])
    if worst["max"] > 0:
        problems.append(f"pixels: max {worst['max']}, mean {worst['mean']:.3f}, "
                        f"changed {worst['changed_pixels'] * 100:.2f}%")
    return (problems or None), worst


def _norm(text):
    # Object addresses in error messages change on every run
    return re.sub(r" at 0x[0-9a-fA-F]+", " at 0x...", text or "")


def compare(a: Path, b: Path, report: Path):
    ra = json.loads((a / "results.json").read_text(encoding="utf-8"))
    rb = json.loads((b / "results.json").read_text(encoding="utf-8"))
    rows, same = [], 0
    names = sorted(set(ra["cases"]) | set(rb["cases"]))
    for name in names:
        ca, cb = ra["cases"].get(name), rb["cases"].get(name)
        if ca is None or cb is None:
            rows.append((name, "only ran on one side", ""))
            continue
        if ca["ok"] != cb["ok"] or (not ca["ok"] and _norm(ca["error"]) != _norm(cb["error"])):
            rows.append((name, "error differs", f"A: {ca.get('error', 'ok')} / B: {cb.get('error', 'ok')}"))
            continue
        if not ca["ok"]:
            rows.append((name, "same error on both", _norm(ca["error"])))
            continue
        if json.dumps(ca["meta"], sort_keys=True) != json.dumps(cb["meta"], sort_keys=True):
            rows.append((name, "metadata differs", f"A: {json.dumps(ca['meta'])[:300]} / B: {json.dumps(cb['meta'])[:300]}"))
        else:
            same += 1
    # Output files
    files_a = {p.relative_to(a) for p in a.rglob("*") if p.is_file() and p.name != "results.json"}
    files_b = {p.relative_to(b) for p in b.rglob("*") if p.is_file() and p.name != "results.json"}
    for rel in sorted(files_a ^ files_b):
        rows.append((str(rel).replace("\\", "/"), "file only on one side", "A" if rel in files_a else "B"))
    file_same = 0
    for rel in sorted(files_a & files_b):
        problems, worst = compare_image_file(a / rel, b / rel)
        key = str(rel).replace("\\", "/")
        if not problems:
            file_same += 1
            continue
        if key.startswith("rembg/") and isinstance(worst, dict) and not any(
                not p.startswith("pixels") for p in problems) \
                and worst["mean"] <= REMBG_MEAN_DIFF_LIMIT and worst["changed_pixels"] <= REMBG_CHANGED_PIXELS_LIMIT:
            rows.append((key, "within rembg tolerance", "; ".join(problems)))
            continue
        rows.append((key, "output differs", "; ".join(problems)))

    lines = [f"# Pillow upgrade comparison: GIF Converter", "",
             f"- A: Pillow {ra['pillow']}, rembg {ra.get('rembg')}  ({a})",
             f"- B: Pillow {rb['pillow']}, rembg {rb.get('rembg')}  ({b})",
             f"- Cases: {len(names)}, metadata identical: {same}",
             f"- Output files compared: {len(files_a & files_b)}, identical pixels: {file_same}",
             f"- rembg tolerance: mean diff <= {REMBG_MEAN_DIFF_LIMIT}, changed pixels <= {REMBG_CHANGED_PIXELS_LIMIT * 100:.0f}%",
             ""]
    if rows:
        lines += ["| Case / file | Result | Detail |", "|---|---|---|"]
        lines += [f"| {n} | {r} | {d.replace('|', '/')} |" for n, r, d in rows]
    else:
        lines.append("No differences.")
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return rows


# --------------------------------------------------------------------------- all
def venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def sh(cmd, **kw):
    print("+", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def resolve_ref(repo: Path, ref: str) -> str:
    for cand in (ref, f"origin/{ref}"):
        if subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "-q", cand + "^{commit}"],
                          capture_output=True).returncode == 0:
            return cand
    sys.exit(f"Can't find {ref} (run git fetch origin first)")


def run_all(args):
    repo = HERE.parent.parent
    work = Path(args.workdir or Path(tempfile.gettempdir()) / "pillow-compare-gif")
    work.mkdir(parents=True, exist_ok=True)
    sides = {}
    for label, ref in (("A", args.base), ("B", args.head)):
        tree = work / f"tree_{label}"
        if not tree.exists():
            sh(["git", "-C", repo, "worktree", "add", "--detach", tree, resolve_ref(repo, ref)])
        venv = work / f"venv_{label}"
        if not venv_python(venv).exists():
            sh([sys.executable, "-m", "venv", venv])
            sh([venv_python(venv), "-m", "pip", "install", "-q", "-r", tree / "requirements.txt"])
        sides[label] = (tree, venv)
    inputs = work / "inputs"
    if not inputs.exists():
        sh([venv_python(sides["A"][1]), HERE, "gen", inputs, "--sample", sides["A"][0] / "sample.gif"])
    for label, (tree, venv) in sides.items():
        out = work / f"out_{label}"
        shutil.rmtree(out, ignore_errors=True)
        cmd = [venv_python(venv), HERE, "run", "--app", tree, "--inputs", inputs, "--out", out,
               "--rembg-model", args.rembg_model]
        if args.skip_rembg:
            cmd.append("--skip-rembg")
        sh(cmd)
    # Decode both sides' outputs with the same Pillow (the head side's)
    sh([venv_python(sides["B"][1]), HERE, "compare", work / "out_A", work / "out_B", "--report", work / "report.md"])
    print(f"\nReport: {work / 'report.md'}")
    print(f"Clean up later with: git worktree remove {work / 'tree_A'} and {work / 'tree_B'}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--base", default="main")
    p.add_argument("--head", default="fix/security-deps-2026-12")
    p.add_argument("--workdir")
    p.add_argument("--rembg-model", default="u2netp")
    p.add_argument("--skip-rembg", action="store_true")
    sub = p.add_subparsers(dest="cmd")
    g = sub.add_parser("gen")
    g.add_argument("out", type=Path)
    g.add_argument("--sample", type=Path)
    r = sub.add_parser("run")
    r.add_argument("--app", type=Path, required=True)
    r.add_argument("--inputs", type=Path, required=True)
    r.add_argument("--out", type=Path, required=True)
    r.add_argument("--rembg-model", default="u2netp")
    r.add_argument("--skip-rembg", action="store_true")
    c = sub.add_parser("compare")
    c.add_argument("a", type=Path)
    c.add_argument("b", type=Path)
    c.add_argument("--report", type=Path, default=Path("report.md"))
    args = p.parse_args()
    if args.cmd == "gen":
        gen(args.out.resolve(), args.sample)
    elif args.cmd == "run":
        run(args.app.resolve(), args.inputs.resolve(), args.out.resolve(), args.rembg_model, args.skip_rembg)
    elif args.cmd == "compare":
        compare(args.a.resolve(), args.b.resolve(), args.report.resolve())
    else:
        run_all(args)


if __name__ == "__main__":
    main()
