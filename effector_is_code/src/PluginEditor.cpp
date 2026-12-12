#include "PluginEditor.h"
#include "EffectorIsCodeUIData.h"

#include <cstring>
#include <optional>
#include <vector>

namespace eic
{

namespace
{
std::optional<juce::WebBrowserComponent::Resource> serveEmbeddedResource (const juce::String& urlPath)
{
    auto cleanPath = urlPath.upToFirstOccurrenceOf ("?", false, false);
    if (cleanPath.startsWithChar ('/'))
        cleanPath = cleanPath.substring (1);
    if (cleanPath.isEmpty() || cleanPath == "index.html")
        cleanPath = "index.html";

    if (cleanPath == "index.html")
    {
        // Build a self-contained HTML response with CSS & JS inlined so WebView2 never
        // blocks module scripts on CORS or sub-resource resolution.
        std::string html;
        html.reserve (static_cast<size_t> (EffectorIsCodeUIData::index_cssSize
                                           + EffectorIsCodeUIData::app_jsSize + 512));
        html += "<!doctype html><html lang=\"en\"><head><meta charset=\"UTF-8\"/>";
        html += "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1.0\"/>";
        html += "<title>EffectorIsCode</title><style>";
        html.append (EffectorIsCodeUIData::index_css,
                     static_cast<size_t> (EffectorIsCodeUIData::index_cssSize));
        html += "</style></head><body><div id=\"root\"></div><script type=\"module\">";
        html.append (EffectorIsCodeUIData::app_js,
                     static_cast<size_t> (EffectorIsCodeUIData::app_jsSize));
        html += "</script></body></html>";

        std::vector<std::byte> bytes (html.size());
        std::memcpy (bytes.data(), html.data(), html.size());
        return juce::WebBrowserComponent::Resource { std::move (bytes), "text/html; charset=utf-8" };
    }

    const char* rawData = nullptr;
    int rawSize = 0;
    juce::String mime = "application/octet-stream";

    if (cleanPath == "assets/app.js")
    {
        rawData = EffectorIsCodeUIData::app_js;
        rawSize = EffectorIsCodeUIData::app_jsSize;
        mime = "application/javascript; charset=utf-8";
    }
    else if (cleanPath == "assets/index.css")
    {
        rawData = EffectorIsCodeUIData::index_css;
        rawSize = EffectorIsCodeUIData::index_cssSize;
        mime = "text/css; charset=utf-8";
    }

    if (rawData == nullptr || rawSize <= 0)
        return std::nullopt;

    std::vector<std::byte> bytes (static_cast<size_t> (rawSize));
    std::memcpy (bytes.data(), rawData, static_cast<size_t> (rawSize));
    return juce::WebBrowserComponent::Resource { std::move (bytes), mime };
}

juce::var jsonToJuceVar (const nlohmann::json& j)
{
    return juce::JSON::parse (juce::String::fromUTF8 (j.dump().c_str()));
}
} // namespace

juce::WebBrowserComponent::Options detail::withEmbeddedUiResources (juce::WebBrowserComponent::Options options)
{
    return options.withResourceProvider (serveEmbeddedResource,
        juce::URL (juce::WebBrowserComponent::getResourceProviderRoot()).getOrigin());
}

EffectorEditor::EffectorEditor (EffectorProcessor& p)
    : AudioProcessorEditor (&p),
      processor_ (p)
{
    const auto userDataDir =
        juce::File::getSpecialLocation (juce::File::tempDirectory)
            .getChildFile ("EffectorIsCode_WebView2");

    const auto options = detail::withEmbeddedUiResources (juce::WebBrowserComponent::Options {})
        .withBackend (juce::WebBrowserComponent::Options::Backend::webview2)
        .withWinWebView2Options (
            juce::WebBrowserComponent::Options::WinWebView2 {}
                .withUserDataFolder (userDataDir)
                .withStatusBarDisabled()
                .withBuiltInErrorPageDisabled()
                .withBackgroundColour (juce::Colour::fromRGB (0xFA, 0xF6, 0xF0)))
        .withNativeIntegrationEnabled (true)
        .withEventListener ("requestState", [this] (const juce::var&)
        {
            pushStateToWebView();
        })
        .withEventListener ("setParam", [this] (const juce::var& payload)
        {
            if (auto* obj = payload.getDynamicObject())
            {
                const int slot = static_cast<int> (obj->getProperty ("slot"));
                const float norm = static_cast<float> (obj->getProperty ("normalized"));
                processor_.setSlotNormalizedFromUi (slot, norm);
            }
        })
        .withEventListener ("setMix", [this] (const juce::var& payload)
        {
            if (auto* obj = payload.getDynamicObject())
                processor_.setMixFromUi (static_cast<float> (obj->getProperty ("value")));
        })
        .withEventListener ("setBypass", [this] (const juce::var& payload)
        {
            if (auto* obj = payload.getDynamicObject())
                processor_.setBypassFromUi (static_cast<bool> (obj->getProperty ("bypass")));
        })
        .withEventListener ("setLabel", [this] (const juce::var& payload)
        {
            if (auto* obj = payload.getDynamicObject())
                processor_.setLabelFromUi (obj->getProperty ("label").toString().toStdString());
        })
        .withEventListener ("setTheme", [this] (const juce::var& payload)
        {
            if (auto* obj = payload.getDynamicObject())
                processor_.setThemeFromUi (obj->getProperty ("theme").toString().toStdString());
        })
        .withEventListener ("setVisualizer", [this] (const juce::var& payload)
        {
            if (auto* obj = payload.getDynamicObject())
                processor_.setVisualizerFromUi (obj->getProperty ("visualizer").toString().toStdString());
        })
        .withEventListener ("compileCode", [this] (const juce::var& payload)
        {
            if (auto* obj = payload.getDynamicObject())
            {
                const auto code = obj->getProperty ("cmajor_code").toString().toStdString();
                processor_.compileCodeFromUiAsync (code);
            }
        });

    webView_ = std::make_unique<juce::WebBrowserComponent> (options);
    addAndMakeVisible (*webView_);

    setResizable (true, true);
    setResizeLimits (660, 440, 1280, 900);
    setSize (790, 510);
    webView_->setBounds (getLocalBounds());
    webView_->goToURL (juce::WebBrowserComponent::getResourceProviderRoot());

    startTimerHz (30);
}

EffectorEditor::~EffectorEditor()
{
    stopTimer();
    webView_.reset();
}

void EffectorEditor::paint (juce::Graphics& g)
{
    g.fillAll (juce::Colour::fromRGB (0xFA, 0xF6, 0xF0));
}

void EffectorEditor::resized()
{
    if (webView_)
        webView_->setBounds (getLocalBounds());
}

void EffectorEditor::pushStateToWebView()
{
    if (! webView_)
        return;
    const auto state = processor_.buildStateJson();
    lastPushedRevision_ = processor_.getUiRevision();
    webView_->emitEventIfBrowserIsVisible ("stateSnapshot", jsonToJuceVar (state));
}

void EffectorEditor::pushTelemetryToWebView()
{
    if (! webView_)
        return;
    const auto t = processor_.readTelemetry();

    nlohmann::json frame {
        { "dryWave", t.dryWave },
        { "wetWave", t.wetWave },
        { "spectrum", t.spectrum },
        { "stereoL", t.stereoL },
        { "stereoR", t.stereoR },
        { "inputRmsDb", t.inputRmsDb },
        { "outputRmsDb", t.outputRmsDb },
        { "gainReductionDb", t.gainReductionDb },
        { "safetyClipped", t.safetyClipped }
    };
    webView_->emitEventIfBrowserIsVisible ("telemetryFrame", jsonToJuceVar (frame));
}

void EffectorEditor::timerCallback()
{
    if (processor_.getUiRevision() != lastPushedRevision_)
        pushStateToWebView();
    pushTelemetryToWebView();
}

} // namespace eic
