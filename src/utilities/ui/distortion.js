// Shared camera correction control for the dashboard and live view.
let correctionState = null;
let correctionPending = false;
let correctionLocked = false;
const correctionButton = document.getElementById('distortion-toggle');

function renderCameraCorrection(state, locked = false) {
  if (correctionState && state.revision < correctionState.revision) return;
  correctionState = state;
  correctionLocked = locked || state.correction_locked === true;
  const enabled = state.undistort_enabled === true;
  correctionButton.textContent = enabled ? 'CORRECTED' : 'ORIGINAL';
  correctionButton.setAttribute('aria-pressed', String(enabled));
  correctionButton.disabled = correctionPending || correctionLocked || !state.calibration_available || Boolean(state.error);
  correctionButton.title = !state.calibration_available
    ? `Distortion correction unavailable: ${state.calibration_error || 'waiting for camera/calibration'}`
    : state.error ? state.error
    : correctionLocked ? 'Wait for camera settings to unlock or interrupt tracking'
    : enabled ? 'Show original camera image' : 'Show the full corrected view with black padding and a translucent distortion grid';
}

correctionButton.addEventListener('click', async () => {
  if (correctionButton.disabled || !correctionState) return;
  correctionPending = true;
  correctionButton.disabled = true;
  try {
    const response = await fetch('/api/camera/undistort', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({enabled: !correctionState.undistort_enabled, revision: correctionState.revision}),
      signal: AbortSignal.timeout(3000)
    });
    const state = await response.json();
    if (!response.ok) throw new Error(state.error || 'Could not change distortion correction');
    renderCameraCorrection(state, correctionLocked);
  } catch (error) {
    if (typeof writeOutput === 'function') writeOutput('CAMERA', error.message, 'error');
    const status = document.getElementById('live-status');
    if (status) { status.textContent = error.message; status.dataset.level = 'error'; }
  } finally {
    correctionPending = false;
    if (correctionState) renderCameraCorrection(correctionState, correctionLocked);
  }
});
