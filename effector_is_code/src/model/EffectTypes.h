#pragma once

#include <array>
#include <cstdint>
#include <map>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

namespace eic
{

static constexpr int kMaxParamSlots = 16;
static constexpr int kWaveSampleCount = 96;
static constexpr int kSpectrumBinCount = 48;
static constexpr int kStereoSampleCount = 64;

struct ParamSpec
{
    int slot = 0;
    std::string id;
    std::string name;
    float minVal = 0.0f;
    float maxVal = 1.0f;
    float defaultVal = 0.0f;
    float step = 0.0f;
    std::string unit;
    std::string group = "Controls";
    std::string widget = "knob"; // "knob", "toggle", "segmented"
    std::vector<std::string> options;
    bool isEvent = true;

    float normalizedToReal (float norm) const
    {
        float clamped = norm < 0.0f ? 0.0f : (norm > 1.0f ? 1.0f : norm);
        float real = minVal + clamped * (maxVal - minVal);
        if (step > 0.0f)
        {
            real = std::round ((real - minVal) / step) * step + minVal;
            if (real < minVal) real = minVal;
            if (real > maxVal) real = maxVal;
        }
        return real;
    }

    float realToNormalized (float real) const
    {
        if (maxVal <= minVal)
            return 0.0f;
        float clamped = real < minVal ? minVal : (real > maxVal ? maxVal : real);
        return (clamped - minVal) / (maxVal - minVal);
    }
};

struct XyPadSpec
{
    std::string label;
    std::string x;
    std::string y;
    std::string group;
};

struct UiManifest
{
    std::string effectName = "Clean Canvas";
    std::string subtitle = "Ready for custom AI Cmajor DSP";
    std::string theme = "peach";
    std::string visualizer = "waveform";
    std::vector<XyPadSpec> xyPads;
    std::map<std::string, std::string> groups;

    nlohmann::json toJson() const
    {
        nlohmann::json pads = nlohmann::json::array();
        for (const auto& p : xyPads)
        {
            pads.push_back ({
                { "label", p.label },
                { "x", p.x },
                { "y", p.y },
                { "group", p.group }
            });
        }
        return {
            { "effect_name", effectName },
            { "subtitle", subtitle },
            { "theme", theme },
            { "visualizer", visualizer },
            { "xy_pads", pads },
            { "groups", groups }
        };
    }

    static UiManifest fromJson (const nlohmann::json& j, const UiManifest& fallback = {})
    {
        UiManifest out = fallback;
        if (! j.is_object())
            return out;
        if (j.contains ("effect_name") && j["effect_name"].is_string())
            out.effectName = j["effect_name"].get<std::string>();
        if (j.contains ("subtitle") && j["subtitle"].is_string())
            out.subtitle = j["subtitle"].get<std::string>();
        if (j.contains ("theme") && j["theme"].is_string())
            out.theme = j["theme"].get<std::string>();
        if (j.contains ("visualizer") && j["visualizer"].is_string())
            out.visualizer = j["visualizer"].get<std::string>();
        if (j.contains ("xy_pads") && j["xy_pads"].is_array())
        {
            out.xyPads.clear();
            for (const auto& item : j["xy_pads"])
            {
                if (! item.is_object()) continue;
                XyPadSpec pad;
                pad.label = item.value ("label", std::string {});
                pad.x = item.value ("x", std::string {});
                pad.y = item.value ("y", std::string {});
                pad.group = item.value ("group", std::string {});
                if (! pad.x.empty() && ! pad.y.empty())
                    out.xyPads.push_back (std::move (pad));
            }
        }
        if (j.contains ("groups") && j["groups"].is_object())
        {
            out.groups.clear();
            for (auto it = j["groups"].begin(); it != j["groups"].end(); ++it)
            {
                if (it.value().is_string())
                    out.groups[it.key()] = it.value().get<std::string>();
            }
        }
        return out;
    }
};

struct CompileDiagnostic
{
    int line = 0;
    int column = 0;
    std::string message;

    nlohmann::json toJson() const
    {
        return {
            { "line", line },
            { "column", column },
            { "message", message }
        };
    }
};

struct TelemetrySnapshot
{
    std::array<float, kWaveSampleCount> dryWave {};
    std::array<float, kWaveSampleCount> wetWave {};
    std::array<float, kSpectrumBinCount> spectrum {};
    std::array<float, kStereoSampleCount> stereoL {};
    std::array<float, kStereoSampleCount> stereoR {};
    float inputRmsDb = -90.0f;
    float outputRmsDb = -90.0f;
    float gainReductionDb = 0.0f;
    bool safetyClipped = false;
};

} // namespace eic
