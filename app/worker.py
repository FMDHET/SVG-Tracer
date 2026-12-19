"""Trace-Prozess. Läuft getrennt von der Oberfläche, damit sie flüssig bleibt und ein
laufender Trace abgebrochen werden kann, sobald ein Regler weiterbewegt wird."""
from __future__ import annotations

import hashlib
import traceback


def worker_main(conn) -> None:
    import engine
    from PIL import ImageChops

    cached_path = None
    source = None
    ops_done = None      # Bearbeitungsschritte, die in base/erase bereits stecken
    base = erase = None  # Bild nach Zuschnitt/Drehung, Radiermaske
    image_key = None
    image = None
    masks: dict = {}
    trace_key = None
    trace = None
    while True:
        try:
            job = conn.recv()
        except (EOFError, OSError):
            return
        if job is None:
            return
        job_id, path, params, want_prepared, ops = job
        try:
            ops = tuple(ops)
            if path != cached_path:
                source = engine.load_image(path)
                cached_path, ops_done, image_key = path, None, None
            if ops != ops_done:
                if ops_done is not None and ops[:len(ops_done)] == ops_done:
                    base, erase = engine.apply_ops(source, ops[len(ops_done):], (base, erase))
                else:
                    base, erase = engine.apply_ops(source, ops)
                ops_done, image_key = ops, None
            color = engine.background_color(base, params)
            if image_key != color:
                image = engine.erased_image(base, erase, color)
                image_key, masks, trace_key = color, {}, None

            def mask_for(tolerance, connected):
                key = (tolerance, connected)
                if key not in masks:
                    if len(masks) > 4:
                        masks.clear()
                    m = engine.background_mask(image, tolerance, connected, color)
                    # Radiertes gilt als Hintergrund, auch mitten im Motiv
                    masks[key] = ImageChops.lighter(m, erase) if erase is not None else m
                return masks[key]

            bg = mask_for(params["bg_tolerance"], params["bg_connected"]) if params["bg_remove"] else None
            eff = engine.effective_params(params, image.size)
            # Regler der Schnittkontur lösen keinen neuen Trace aus
            key = repr(sorted((k, v) for k, v in eff.items()
                              if not k.startswith("cut_") and k not in engine.LASER_KEYS))
            if key != trace_key:
                trace = engine.run_trace(image, eff, bg)
                trace.sig = hashlib.md5((key + repr(ops)).encode()).hexdigest()[:16]
                trace_key = key
            cut_bg = mask_for(params["cut_tolerance"], True) if params["cut_enable"] else None
            result = engine.with_cut(trace, image, cut_bg, params)
            extra = {"prepared": None, "mask": None}
            if want_prepared:
                im = engine.preprocess(image, eff, bg)
                extra["prepared"] = (im.width, im.height, im.tobytes())
            if erase is not None:
                extra["mask"] = (erase.width, erase.height, erase.tobytes())
            conn.send((job_id, "ok", result, extra))
        except Exception as exc:  # an die Oberfläche melden statt den Prozess zu verlieren
            traceback.print_exc()
            conn.send((job_id, "error", f"{type(exc).__name__}: {exc}", None))
