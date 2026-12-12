#pragma once

#include "../model/EffectTypes.h"

namespace eic
{

inline const char* getStarterCmajorCode()
{
    return R"CMAJ(processor PastelTone
{
    input stream float<2> in;
    output stream float<2> out;

    input event float drive    [[ name: "Drive",  min: 0.0,   max: 18.0,    init: 0.0,    unit: "dB" ]];
    input event float tone     [[ name: "Tone",   min: 500.0, max: 18000.0, init: 18000.0, unit: "Hz" ]];
    input event float width    [[ name: "Width",  min: 0.0,   max: 150.0,   init: 100.0,  unit: "%" ]];
    input event float outGain  [[ name: "Output", min: -12.0, max: 12.0,    init: 0.0,    unit: "dB" ]];

    float driveLin = 1.0f;
    float cutoffHz = 18000.0f;
    float stereoWidth = 1.0f;
    float postGain = 1.0f;
    float<2> lpState = 0.0f;

    event drive (float v)   { driveLin = std::levels::dBtoGain (v); }
    event tone (float v)    { cutoffHz = v; }
    event width (float v)   { stereoWidth = v * 0.01f; }
    event outGain (float v) { postGain = std::levels::dBtoGain (v); }

    void main()
    {
        loop
        {
            let driven = in * driveLin;
            let shaped = (driveLin > 1.02f) ? tanh (driven) : driven;

            let nyquist = float (processor.frequency) * 0.45f;
            let fc = clamp (cutoffHz, 80.0f, nyquist);
            let alpha = (cutoffHz >= 17500.0f) ? 1.0f : clamp (1.0f - exp (-6.2831853f * fc / float (processor.frequency)), 0.002f, 1.0f);
            lpState += (shaped - lpState) * alpha;

            let mid = (lpState[0] + lpState[1]) * 0.5f;
            let side = (lpState[0] - lpState[1]) * 0.5f * stereoWidth;
            out <- float<2> (mid + side, mid - side) * postGain;
            advance();
        }
    }
}
)CMAJ";
}

inline UiManifest getStarterUiManifest()
{
    UiManifest m;
    m.effectName = "Pastel Tone";
    m.subtitle = "Clean starter canvas · ready for AI Cmajor DSP";
    m.theme = "peach";
    m.visualizer = "waveform";
    m.xyPads = {
        { "Drive × Tone", "drive", "tone", "Sculpt" }
    };
    m.groups = {
        { "drive", "Sculpt" },
        { "tone", "Sculpt" },
        { "width", "Space" },
        { "outGain", "Space" }
    };
    return m;
}

} // namespace eic
