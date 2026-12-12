#include "PluginEditor.h"

#include <array>
#include <iostream>
#include <memory>
#include <string_view>

namespace
{
std::string_view asText (const juce::WebBrowserComponent::Resource& resource)
{
    return { reinterpret_cast<const char*> (resource.data.data()), resource.data.size() };
}

bool embeddedUiIsSelfContained()
{
    const auto options = eic::detail::withEmbeddedUiResources ({});
    const auto origin = juce::URL (juce::WebBrowserComponent::getResourceProviderRoot()).getOrigin();
    if (origin.isEmpty() || options.getAllowedOrigin() != origin)
        return false;

    const auto provider = options.getResourceProvider();
    if (! provider)
        return false;

    const auto index = provider ("/");
    const auto script = provider ("/assets/app.js");
    const auto style = provider ("/assets/index.css");
    if (! index || ! script || ! style || script->data.empty() || style->data.empty())
        return false;

    const auto html = asText (*index);
    const auto styleTag = html.find ("<style>");
    const auto scriptTag = html.find ("<script type=\"module\">");
    return index->mimeType.startsWith ("text/html")
        && styleTag != std::string_view::npos && scriptTag != std::string_view::npos
        && html.substr (styleTag + std::string_view ("<style>").size()).starts_with (asText (*style))
        && html.substr (scriptTag + std::string_view ("<script type=\"module\">").size()).starts_with (asText (*script));
}

bool browserFillsEditor (eic::EffectorProcessor& processor)
{
    const std::unique_ptr<juce::AudioProcessorEditor> editor (processor.createEditor());
    for (const auto* child : editor->getChildren())
        if (const auto* browser = dynamic_cast<const juce::WebBrowserComponent*> (child))
        {
            if (browser->getBounds().isEmpty() || browser->getBounds() != editor->getLocalBounds())
                return false;

            editor->setSize (850, 550);
            return browser->getBounds() == editor->getLocalBounds();
        }

    return false;
}

bool hasExpectedHostParameterIds (const eic::EffectorProcessor& processor)
{
    constexpr std::array ids {
        "mix", "bypass", "slot_00", "slot_01", "slot_02", "slot_03", "slot_04", "slot_05",
        "slot_06", "slot_07", "slot_08", "slot_09", "slot_10", "slot_11", "slot_12", "slot_13",
        "slot_14", "slot_15"
    };
    const auto& params = processor.getParameters();
    if (static_cast<size_t> (params.size()) != ids.size())
        return false;

    for (int i = 0; i < params.size(); ++i)
    {
        const auto* param = dynamic_cast<const juce::AudioProcessorParameterWithID*> (params[i]);
        if (param == nullptr || param->getParameterID() != ids[static_cast<size_t> (i)] || ! param->isAutomatable())
            return false;
    }
    return true;
}

bool hostParameterIdsSurvivePatchChange (eic::EffectorProcessor& processor)
{
    const auto state = processor.buildStateJson();
    const auto summary = processor.buildStateJson (true);
    if (! hasExpectedHostParameterIds (processor) || state.at ("params").empty()
        || summary.at ("param_count") != state.at ("params").size()
        || summary.contains ("params") || summary.contains ("cmajor_code")
        || summary.contains ("ui_manifest") || summary.contains ("diagnostics"))
        return false;

    constexpr auto passthrough = R"cmajor(
        processor PassThrough
        {
            input stream float<2> in;
            output stream float<2> out;
            void main() { loop { out <- in; advance(); } }
        }
    )cmajor";
    const auto deployed = processor.handleDeployJson ({ { "cmajor_code", passthrough }, { "mix", 0.375f },
                                                       { "ui_manifest", { { "effect_name", "Dry" } } } });
    const auto failed = processor.handleDeployJson ({ { "cmajor_code", "invalid" }, { "mix", 1.0f } });
    const auto after = processor.buildStateJson();
    return deployed.value ("ok", false)
        && std::abs (deployed.value ("mix", -1.0f) - 0.375f) < 0.001f
        && ! failed.value ("ok", true)
        && std::abs (after.at ("mix").get<float>() - 0.375f) < 0.001f
        && after.at ("params").empty() && after.at ("xy_pads").empty()
        && after.at ("cmajor_code") == passthrough
        && hasExpectedHostParameterIds (processor);
}
} // namespace

int main()
{
    const juce::ScopedJuceInitialiser_GUI gui;
    eic::EffectorProcessor processor;
    const auto resourcesOk = embeddedUiIsSelfContained();
    const auto boundsOk = browserFillsEditor (processor);
    const auto hostParametersOk = hostParameterIdsSurvivePatchChange (processor);

    if (! resourcesOk)
        std::cerr << "Editor options must serve a self-contained HTML page from the resource provider origin.\n";
    if (! boundsOk)
        std::cerr << "WebView must fill the editor at construction and after resizing.\n";
    if (! hostParametersOk)
        std::cerr << "Patch replacement must preserve the ordered host automation parameter IDs.\n";

    return resourcesOk && boundsOk && hostParametersOk ? 0 : 1;
}
