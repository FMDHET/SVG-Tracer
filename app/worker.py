"""Trace-Prozess. Läuft getrennt von der Oberfläche, damit sie flüssig bleibt und ein
laufender Trace abgebrochen werden kann, sobald ein Regler weiterbewegt wird."""
from __future__ import annotations

import hashlib
import traceback


def worker_main(conn) -> None:
    import engine
    previous = engine.POOL_ENABLED
    engine.POOL_ENABLED = True
    try:
        _run(conn)
    finally:
        engine.POOL_ENABLED = previous
        engine.close_pool()


def _run(conn) -> None:
    import engine
    from PIL import Image, ImageChops

    cached_key = None    # (Pfad, Ladezähler der Oberfläche): ändert sich einer, ist es ein anderes Bild
    source = None
    ops_done = None      # Bearbeitungsschritte, die in base/erase bereits stecken
    base = erase = None  # Bild nach Zuschnitt/Drehung, Radiermaske
    image_key = None
    image = None
    masks: dict = {}
    trace_key = None
    trace = None
    pre_key = pre = None
    small_key = small = small_erase = None
    while True:
        try:
            job = conn.recv()
        except (EOFError, OSError):
            return
        if job is None:
            return
        job_id, path, params, want_prepared, ops, draft = job[:6]
        stamp = job[6] if len(job) > 6 else None
        try:
            ops = tuple(ops)
            if (path, stamp) != cached_key:
                # Anderes Bild (oder dieselbe Datei neu geöffnet): Nichts aus dem vorigen darf überleben –
                # auch nicht die Bildvorbereitung, die Masken, der Trace und die Schnellvorschau.
                cached_key = None
                source = base = erase = image = None
                ops_done = image_key = None
                masks = {}
                trace_key = trace = None
                pre_key = pre = None
                small_key = small = small_erase = None
                source = engine.load_image(path)
                cached_key = (path, stamp)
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
                chroma, smooth = bool(params["bg_chroma"]), int(params["bg_smooth"])
                key = (tolerance, connected, chroma, smooth)
                if key not in masks:
                    if len(masks) > 4:
                        masks.clear()
                    m = engine.background_mask(image, tolerance, connected, color, chroma, smooth)
                    # Radiertes gilt als Hintergrund, auch mitten im Motiv
                    masks[key] = ImageChops.lighter(m, erase) if erase is not None else m
                return masks[key]

            if draft:
                # Schnellvorschau auf einem verkleinerten Bild; das volle Ergebnis folgt sofort danach
                g, dp = engine.draft_setup(image.size, engine.effective_params(params, image.size))
                dp = {k: v for k, v in dp.items() if k != "_regions"}  # Bereiche erst im vollen Ergebnis
                if small_key != (ops, color):
                    size = (max(1, round(image.width * g)), max(1, round(image.height * g)))
                    small = image.resize(size, Image.BILINEAR) if g < 1 else image
                    small_erase = erase.resize(size, Image.NEAREST) if (erase is not None and g < 1) else erase
                    small_key = (ops, color)
                dbg = None
                if params["bg_remove"]:
                    dbg = engine.background_mask(small, params["bg_tolerance"], params["bg_connected"],
                                                 color, bool(params["bg_chroma"]), int(dp["bg_smooth"]))
                    if small_erase is not None:
                        dbg = ImageChops.lighter(dbg, small_erase)
                from dataclasses import replace
                result = replace(engine.run_trace(small, dp, dbg), out_size=image.size)
                conn.send((job_id, "ok", result, {"prepared": None, "mask": None, "draft": True}))
                continue

            bg = mask_for(params["bg_tolerance"], params["bg_connected"]) if params["bg_remove"] else None
            eff = engine.effective_params(params, image.size)
            # Regler der Schnittkontur lösen keinen neuen Trace aus
            key = repr(sorted((k, v) for k, v in eff.items()
                              if not k.startswith("cut_") and k not in engine.LASER_KEYS))
            if key != trace_key:
                # Die Bildvorbereitung bleibt gültig, solange nur Trace-Regler bewegt werden
                pk = (ops, color, tuple(eff.get(k) for k in engine.PREP_KEYS),
                      params["bg_remove"] and (params["bg_tolerance"], params["bg_connected"],
                                               params["bg_chroma"], params["bg_smooth"]))
                if pk != pre_key:
                    pre, pre_key = engine.preprocess(image, eff, bg), pk
                trace = engine.run_trace(image, eff, bg, pre)
                trace.sig = hashlib.md5((key + repr(ops)).encode()).hexdigest()[:16]
                trace_key = key
            cut_bg = mask_for(params["cut_tolerance"], True) if params["cut_enable"] else None
            result = engine.with_cut(trace, image, cut_bg, params)
            extra = {"prepared": None, "mask": None, "draft": False}
            if want_prepared:
                im = pre if pre_key is not None and trace_key == key and pre is not None else engine.preprocess(image, eff, bg)
                extra["prepared"] = (im.width, im.height, im.tobytes())
            if erase is not None:
                extra["mask"] = (erase.width, erase.height, erase.tobytes())
            conn.send((job_id, "ok", result, extra))
        except (Exception, BaseException) as exc:  # auch ein Absturz im Vektorisierer (Rust-Panik) darf den Prozess nicht beenden
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise
            traceback.print_exc()
            conn.send((job_id, "error", f"{type(exc).__name__}: {exc}", None))
