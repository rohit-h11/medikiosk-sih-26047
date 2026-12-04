const { setTimeout: delay } = require('node:timers/promises');

async function waitForBackend() {
  // Allow two 30-second dialogue probes, up to 90 seconds for embeddings, and process startup.
  const deadline = Date.now() + 165_000;
  while (Date.now() < deadline) {
    try {
      const response = await fetch('http://127.0.0.1:8000/health', {
        signal: AbortSignal.timeout(1_000),
      });
      if (response.ok && (await response.json()).startup_ready === true) return;
    } catch {
      // Uvicorn starts accepting requests after its startup checks pass.
    }
    await delay(500);
  }
  throw new Error('Backend did not become ready. See the backend terminal for startup errors.');
}

waitForBackend().catch((error) => {
  console.error(error.message);
  process.exitCode = 1;
});
