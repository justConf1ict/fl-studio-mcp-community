#pragma once

#include <atomic>
#include <filesystem>
#include <functional>
#include <memory>
#include <string>
#include <thread>

#include <nlohmann/json.hpp>

namespace eic
{

struct InstanceHandlers
{
    std::function<nlohmann::json(bool summary)> onGetState;
    std::function<nlohmann::json (const nlohmann::json&)> onDeploy;
    std::function<nlohmann::json (const nlohmann::json&)> onSetParams;
    std::function<nlohmann::json (const nlohmann::json&)> onSetLabel;
};

/**
 * Localhost-only ephemeral HTTP/JSON IPC server for one EffectorIsCode VST3 instance.
 *
 * Writes an atomic discovery JSON under %LOCALAPPDATA%\EffectorIsCode\instances\<id>.json
 * (or EFFECTOR_DISCOVERY_DIR when overridden in tests) so FL Studio MCP can discover
 * every live mixer instance with zero port conflicts.
 */
class InstanceServer
{
public:
    InstanceServer (std::string instanceId, InstanceHandlers handlers);
    ~InstanceServer();

    InstanceServer (const InstanceServer&) = delete;
    InstanceServer& operator= (const InstanceServer&) = delete;

    bool start();
    void stop();

    /** Refreshes the discovery manifest file with current metadata. */
    void publishDiscovery (const std::string& label,
                           const std::string& trackName,
                           const std::string& effectName,
                           const std::string& theme);

    int getPort() const noexcept { return port_.load (std::memory_order_relaxed); }
    const std::string& getInstanceId() const noexcept { return instanceId_; }
    const std::string& getAuthToken() const noexcept { return authToken_; }
    static std::filesystem::path getDiscoveryDirectory();
    static std::string generateUuid();
    static std::string generateToken();

private:
    bool verifyAuth (const std::string& authHeader) const;
    void removeDiscoveryFile();

    std::string instanceId_;
    std::string authToken_;
    InstanceHandlers handlers_;

    struct Impl;
    std::unique_ptr<Impl> impl_;
    std::atomic<int> port_ { 0 };
    std::atomic<bool> running_ { false };
    std::thread serverThread_;
    std::filesystem::path discoveryPath_;
};

} // namespace eic
