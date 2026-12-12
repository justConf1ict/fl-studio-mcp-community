#include "../src/dsp/CmajorEngine.h"
#include "../src/dsp/SafetyGuard.h"
#include "../src/ipc/InstanceServer.h"
#include "../src/presets/StarterPatches.h"

#ifdef _WIN32
 #ifndef WIN32_LEAN_AND_MEAN
  #define WIN32_LEAN_AND_MEAN
 #endif
 #ifndef NOMINMAX
  #define NOMINMAX
 #endif
#endif

#include <httplib.h>

#include <algorithm>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <string>
#include <vector>

using namespace eic;

namespace
{

int gFailures = 0;

void check (bool cond, const std::string& msg)
{
    if (! cond)
    {
        std::cerr << "[FAIL] " << msg << "\n";
        ++gFailures;
    }
    else
    {
        std::cout << "[PASS] " << msg << "\n";
    }
}

void testSafetyGuard()
{
    SafetyGuard guard;
    guard.prepare (48000.0);

    // 1. NaN / Inf sanitization & hard ceiling
    const int n = 256;
    std::vector<float> dryL (n, 0.2f), dryR (n, 0.2f);
    std::vector<float> wetL (n, 0.0f), wetR (n, 0.0f);
    wetL[0] = std::numeric_limits<float>::quiet_NaN();
    wetR[1] = std::numeric_limits<float>::infinity();
    wetL[2] = -std::numeric_limits<float>::infinity();
    for (int i = 3; i < n; ++i)
    {
        wetL[i] = 100.0f * std::sin (0.1f * static_cast<float> (i));
        wetR[i] = -100.0f * std::sin (0.1f * static_cast<float> (i));
    }

    guard.processBlock (dryL.data(), dryR.data(), wetL.data(), wetR.data(), n, 1.0f, false);

    bool allFiniteAndCapped = true;
    for (int i = 0; i < n; ++i)
    {
        if (! std::isfinite (wetL[i]) || ! std::isfinite (wetR[i]) ||
            std::fabs (wetL[i]) > SafetyGuard::kHardCeiling + 1e-4f ||
            std::fabs (wetR[i]) > SafetyGuard::kHardCeiling + 1e-4f)
        {
            allFiniteAndCapped = false;
            break;
        }
    }

    check (allFiniteAndCapped, "SafetyGuard keeps all samples finite and <= +6 dBFS");
    check (guard.getFaultCount() == 3, "SafetyGuard counts exact NaN/Inf faults (3)");
    check (guard.wasRecentlyClipped(), "SafetyGuard reports safety clipping active");

    // 2. Transparency below 0 dBFS
    bool clipped = false;
    const float passthrough = SafetyGuard::applySoftCeiling (0.75f, clipped);
    check (std::fabs (passthrough - 0.75f) < 1e-6f && ! clipped,
           "SafetyGuard soft ceiling is strictly transparent below 0 dBFS");

    // 3. DC blocker settles constant DC offset toward 0
    SafetyGuard dcGuard;
    dcGuard.prepare (48000.0);
    std::vector<float> zeroDry (4096, 0.0f);
    std::vector<float> dcL (4096, 0.5f), dcR (4096, 0.5f);
    for (int b = 0; b < 8; ++b)
    {
        std::fill (dcL.begin(), dcL.end(), 0.5f);
        std::fill (dcR.begin(), dcR.end(), 0.5f);
        dcGuard.processBlock (zeroDry.data(), zeroDry.data(), dcL.data(), dcR.data(), 4096, 1.0f, false);
    }
    check (std::fabs (dcL.back()) < 0.08f, "SafetyGuard DC blocker removes steady DC offset");

    // A saved bypass or fully dry mix must be dry from the first sample after prepare().
    for (bool bypass : { false, true })
    {
        SafetyGuard restored;
        restored.prepare (48000.0);
        std::fill (wetL.begin(), wetL.end(), -0.5f);
        std::fill (wetR.begin(), wetR.end(), -0.5f);
        restored.processBlock (dryL.data(), dryR.data(), wetL.data(), wetR.data(), n,
                               bypass ? 1.0f : 0.0f, bypass);
        check (wetL == dryL && wetR == dryR, "Restored dry or bypassed state has no wet startup transient");
        const auto frame = restored.readTelemetry();
        check (frame.wetWave.front() == dryL.front() && frame.inputRmsDb == frame.outputRmsDb,
               "Editor sees the processed waveform and matching meter levels");
        restored.processBlock (dryL.data(), dryR.data(), wetL.data(), wetR.data(), n, 1.0f, false);
        check (wetL.front() > 0.19f, "Live bypass and mix changes still ramp smoothly");
    }
}

void testCmajorEngine()
{
    const bool loaded = CmajorEngine::initialiseLibrary();
    check (loaded, "CmajorEngine locates and loads CmajPerformer.dll (" + CmajorEngine::getLoadedLibraryPath() + ")");
    if (! loaded)
        return;

    CmajorEngine engine;
    engine.prepare (48000.0, 512);

    // 1. Compile starter patch
    auto starterReport = engine.compileAndSwap (getStarterCmajorCode());
    check (starterReport.ok, "CmajorEngine compiles starter PastelTone patch");
    check (starterReport.params.size() == 4, "Starter patch exposes 4 parameters");

    // 2. Compile a pure gain patch and verify exact amplitude boost (+6 dB => ~2.0x)
    const std::string gainPatch = R"CMAJ(
processor GainTest
{
    input stream float<2> in;
    output stream float<2> out;
    input event float gainDb [[ name: "Gain", min: -24.0, max: 12.0, init: 6.0206, unit: "dB" ]];
    float g = 2.0f;
    event gainDb (float v) { g = std::levels::dBtoGain (v); }
    void main()
    {
        loop
        {
            out <- in * g;
            advance();
        }
    }
}
)CMAJ";

    auto gainReport = engine.compileAndSwap (gainPatch);
    check (gainReport.ok, "CmajorEngine compiles GainTest patch");

    const int n = 512;
    std::vector<float> inL (n), inR (n), outL (n, 0.0f), outR (n, 0.0f);
    for (int i = 0; i < n; ++i)
    {
        const float s = 0.25f * std::sin (2.0f * 3.14159265f * 440.0f * static_cast<float> (i) / 48000.0f);
        inL[i] = s;
        inR[i] = s;
    }

    // Run 4 blocks so 15 ms crossfade finishes completely
    for (int b = 0; b < 4; ++b)
        engine.processBlock (inL.data(), inR.data(), outL.data(), outR.data(), n);

    double inRms = 0.0, outRms = 0.0;
    for (int i = 0; i < n; ++i)
    {
        inRms += inL[i] * inL[i];
        outRms += outL[i] * outL[i];
    }
    const double ratio = std::sqrt (outRms / inRms);
    check (std::fabs (ratio - 2.0) < 0.05, "GainTest boosts signal by ~2.0x (+6 dB), actual ratio=" + std::to_string (ratio));

    // 3. Invalid Cmajor code returns structured diagnostics AND leaves active audio untouched
    auto badReport = engine.compileAndSwap ("processor Broken { syntax error here ??? }");
    check (! badReport.ok && ! badReport.diagnostics.empty(),
           "Invalid Cmajor code fails with structured diagnostics");

    engine.processBlock (inL.data(), inR.data(), outL.data(), outR.data(), n);
    double outRmsAfterBad = 0.0;
    for (int i = 0; i < n; ++i)
        outRmsAfterBad += outL[i] * outL[i];
    const double ratioAfterBad = std::sqrt (outRmsAfterBad / inRms);
    check (std::fabs (ratioAfterBad - 2.0) < 0.05,
           "Active GainTest continues running cleanly after compile failure");

    // 4. Parameter update changes live DSP output (-6 dB => ~0.5x)
    engine.setSlotRealValue (0, -6.0206f);
    engine.processBlock (inL.data(), inR.data(), outL.data(), outR.data(), n);
    double attenRms = 0.0;
    for (int i = 0; i < n; ++i)
        attenRms += outL[i] * outL[i];
    const double attenRatio = std::sqrt (attenRms / inRms);
    check (std::fabs (attenRatio - 0.5) < 0.05,
           "Live parameter change adjusts gain to ~0.5x (-6 dB), actual ratio=" + std::to_string (attenRatio));

    // Crossfading identical correlated signals should not create a +3 dB swell.
    const std::map<std::string, float> sameGain { { "gainDb", -6.0206f } };
    check (engine.compileAndSwap (gainPatch, nullptr, &sameGain).ok, "Reload the same gain setting");
    std::vector<float> constant (3072, 0.2f), a (3072), b (3072);
    engine.processBlock (constant.data(), constant.data(), a.data(), b.data(), 3072);
    check (std::all_of (a.begin(), a.end(), [] (float sample) { return std::fabs (sample - 0.1f) < 1.0e-4f; }),
           "Reloading identical audio is level-matched throughout an oversized callback");

    engine.reclaimRetired();
}

void testInstanceServer()
{
    InstanceHandlers h;
    h.onGetState = [] (bool summary) { return nlohmann::json { { "summary", summary }, { "ok", true }, { "effect_name", "UnitTestFX" } }; };
    h.onDeploy = [] (const nlohmann::json& b)
    {
        return nlohmann::json { { "ok", b.contains ("cmajor_code") }, { "compile_ms", 12 } };
    };
    h.onSetParams = [] (const nlohmann::json&) { return nlohmann::json { { "ok", true } }; };
    h.onSetLabel = [] (const nlohmann::json&) { return nlohmann::json { { "ok", true } }; };

    InstanceServer server ("unit-test-instance", std::move (h));
    check (server.start() && server.getPort() > 0, "InstanceServer binds ephemeral localhost port");
    server.publishDiscovery ("Insert 1 · Test", "Insert 1", "UnitTestFX", "mint");

    httplib::Client cli ("127.0.0.1", server.getPort());
    auto unauth = cli.Get ("/state");
    check (unauth && unauth->status == 401, "InstanceServer rejects unauthenticated requests with 401");

    httplib::Headers auth { { "Authorization", "Bearer " + server.getAuthToken() } };
    auto summary = cli.Get ("/state?summary=1", auth);
    check (summary && summary->status == 200 && nlohmann::json::parse (summary->body).at ("summary") == true,
           "Summary query reaches the processor");
    auto okRes = cli.Get ("/state", auth);
    check (okRes && okRes->status == 200, "InstanceServer accepts bearer-authenticated GET /state");
    if (okRes)
    {
        auto parsed = nlohmann::json::parse (okRes->body);
        check (parsed.value ("effect_name", std::string {}) == "UnitTestFX",
               "GET /state returns handler JSON payload");
    }

    const auto discFile = InstanceServer::getDiscoveryDirectory() / "unit-test-instance.json";
    check (std::filesystem::exists (discFile), "Discovery manifest written to disk");

    auto refresh = [&server] (const std::string& label)
    {
        for (int i = 0; i < 10; ++i)
            server.publishDiscovery (label, "Insert 1", "UnitTestFX", "mint");
    };
    std::thread timer (refresh, "Timer");
    refresh ("Editor");
    timer.join();
    {
        std::ifstream file (discFile);
        const auto manifest = nlohmann::json::parse (file, nullptr, false);
        check (manifest.is_object() && (manifest.at ("label") == "Timer" || manifest.at ("label") == "Editor"),
               "Concurrent refresh leaves a complete, updated discovery manifest");
    }
    server.stop();
    server.publishDiscovery ("Late update", "", "", "");
    check (! std::filesystem::exists (discFile), "Discovery manifest removed cleanly on stop()");
}

} // namespace

int main()
{
    std::cout << "=== EffectorIsCode Core C++ Tests ===\n";
    testSafetyGuard();
    testCmajorEngine();
    testInstanceServer();

    if (gFailures > 0)
    {
        std::cerr << "\nFAILED with " << gFailures << " error(s).\n";
        return 1;
    }
    std::cout << "\nALL CORE C++ TESTS PASSED.\n";
    return 0;
}
