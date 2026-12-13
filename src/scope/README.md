# SCOPE vision

SCOPE owns local camera capture, preview encoding, object detection, surgical segmentation, optical-flow refinement, and stage recognition.

## Modules

- `capture.py` opens the camera for both the live feed and the calibration recorder.
- `intrinsics.py` validates the lens model and caches full-view remap tables and a preview grid.
- `calibrate/` records calibration clips and solves camera intrinsics offline.
- `camera.py` captures and publishes frames, runs optional inference workers, and records camera/perception events.
- `yolo.py` implements Test-mode object detection and target selection.
- `surgical.py`, `temporal.py`, and `catalog.py` implement Full-mode segmentation and stage recognition.
- `flow.py` provides display-only temporal refinement.

The flex-endo profile in `config/flex-endo.example.json` selects camera index/format, model paths, and camera roll calibration. Model preparation lives in [`../utilities/README.md`](../utilities/README.md).

`-NoSCOPE` keeps the camera feed available but does not start YOLO or stage inference. It also disables tracking and SCOPE controls. This is different from disconnecting the camera.

For Test mode, copy `yolov8n.pt` to `models/scope/yolov8n.pt` after cloning. Git ignores the checkpoint. Full mode requires the paired Gastro28 segmentation and temporal checkpoints. Tracking requires a fresh observation for the selected category.

## Camera intrinsics and distortion correction

Use the same lens, camera, zoom settings and capture resolution for calibration and deployment. The recorder reads the active flex-endo profile, including camera index, resolution, frame rate and FourCC. The intrinsics path defaults to `calibration/camera_intrinsics.json` for older profiles. Set `camera.intrinsics_path` in `config/flex-endo.local.json` to override it. Relative paths in profiles resolve from the repository root. The separate `roll_offset_deg` setting describes camera mounting orientation.

From the repository root, activate the `crf` environment and stop CRF to release the camera. Use a fresh filename for each clip.

```powershell
python src/scope/calibrate/record.py --output calibration/videos/board.avi
python src/scope/calibrate/calib.py calibration/videos/board.avi
```

1. The default GP700-50-12x9 board has 12 × 9 squares, 11 × 8 **inner corners** and a 50 mm pitch. Check the physical board and adjust `--columns`, `--rows` or `--square-mm` if needed.
2. Wait for the 5-second countdown. During the 60-second recording, move the entire board through the center, edges and corners at different distances and tilts. Keep the board sharp and fully visible. Use `--delay`, `--seconds` or `--no-preview` to change the recording behavior. Q, Esc and Ctrl+C stop capture early. The AVI contains clean frames and the adjacent JSON records actual frame size and timing.
3. The solver samples every 0.5 seconds, removes near-duplicates and rejects views above 1.5 px RMS reprojection error. It requires at least 15 distinct accepted views by default. Use `--model fisheye` for a fisheye lens. The default model is `pinhole`. A successful solve replaces the configured intrinsics file after validating the full image mapping. Use `--output` to save a candidate elsewhere. Keep measured files and clips under the ignored `calibration/` directory.
4. Restart the [launcher](../../README.md#run). For camera preview alone, use `-NoFlexEndo -NoLLM -NoSCOPE`. Click **ORIGINAL** at the lower left in either the dashboard or `/live`. Both views switch to **CORRECTED**. At 1× zoom, check that straight edges appear straight and the full image fits inside the frame. Black padding preserves the full field of view. The grid shows how the original image coordinates transform. Check the image edges as well as the reprojection error.

Each session starts in **ORIGINAL**. Missing, invalid or resolution-mismatched intrinsics leave the original stream available. Hover over the disabled button for details. Use **INTERRUPT** before switching during tracking. A change invalidates old observations and resets optical flow and stage history. Correction remains available with `-NoSCOPE`.

When enabled, detection, segmentation, tracking and stage recognition use the clean corrected image. The grid is drawn only on the preview copy. Recordings retain the original capture in `camera_raw.mjpeg` and the displayed image in `camera.mjpeg`. The frame event records `undistort_enabled`.
