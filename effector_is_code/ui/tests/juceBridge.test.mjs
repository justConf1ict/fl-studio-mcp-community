import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import ts from "typescript";

test("the JS bridge initializes from a postMessage-only host and exchanges events", async () => {
  const sent = [];
  const host = {
    postMessage(message) {
      assert.equal(this, host);
      sent.push(JSON.parse(message));
    }
  };
  globalThis.window = { __JUCE__: host };

  try {
    const source = await readFile(new URL("../src/bridge/juceBridge.ts", import.meta.url), "utf8");
    const { outputText } = ts.transpileModule(source, {
      compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext }
    });
    const { juceBridge } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`);
    assert.equal(juceBridge.nativeMode, true);

    const states = [];
    const frames = [];
    const stopState = juceBridge.subscribeState((state) => states.push(state));
    const stopTelemetry = juceBridge.subscribeTelemetry((frame) => frames.push(frame));
    juceBridge.setParamNormalized(2, 1.5);
    assert.deepEqual(sent, [
      { eventId: "requestState", payload: {} },
      { eventId: "setParam", payload: { slot: 2, normalized: 1 } }
    ]);

    host.backend.emitByBackend("stateSnapshot", '{"label":"Insert 1"}');
    host.backend.emitByBackend("telemetryFrame", '{"safetyClipped":false}');
    stopState();
    stopTelemetry();
    host.backend.emitByBackend("stateSnapshot", '{"label":"Insert 2"}');
    host.backend.emitByBackend("telemetryFrame", '{"safetyClipped":true}');
    assert.deepEqual(states, [{ label: "Insert 1" }]);
    assert.deepEqual(frames, [{ safetyClipped: false }]);

    const removed = host.backend.addEventListener("probe", () => assert.fail("removed listener ran"));
    host.backend.removeEventListener(removed);
    host.backend.emitByBackend("probe", "{}");
  } finally {
    delete globalThis.window;
  }
});
