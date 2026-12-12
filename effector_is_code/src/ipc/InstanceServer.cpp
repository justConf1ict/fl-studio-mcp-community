#include "InstanceServer.h"

#ifdef _WIN32
 #ifndef WIN32_LEAN_AND_MEAN
  #define WIN32_LEAN_AND_MEAN
 #endif
 #ifndef NOMINMAX
  #define NOMINMAX
 #endif
#endif

#include <httplib.h>

#include <chrono>
#include <cstdlib>
#include <fstream>
#include <iomanip>
#include <mutex>
#include <random>
#include <sstream>

#ifdef _WIN32
 #include <process.h>
#else
 #include <unistd.h>
#endif

namespace eic
{

namespace
{
int currentPid()
{
#ifdef _WIN32
    return _getpid();
#else
    return static_cast<int> (getpid());
#endif
}

std::string isoUtcNow()
{
    const auto now = std::chrono::system_clock::now();
    const auto t = std::chrono::system_clock::to_time_t (now);
    std::tm tmUtc {};
#ifdef _WIN32
    gmtime_s (&tmUtc, &t);
#else
    gmtime_r (&t, &tmUtc);
#endif
    std::ostringstream oss;
    oss << std::put_time (&tmUtc, "%Y-%m-%dT%H:%M:%SZ");
    return oss.str();
}

std::string randomHex (size_t numBytes)
{
    std::random_device rd;
    std::mt19937_64 gen (rd());
    std::uniform_int_distribution<uint32_t> dist (0, 255);
    std::ostringstream oss;
    oss << std::hex << std::setfill ('0');
    for (size_t i = 0; i < numBytes; ++i)
        oss << std::setw (2) << dist (gen);
    return oss.str();
}
} // namespace

struct InstanceServer::Impl
{
    httplib::Server server;
    std::mutex discoveryMutex;
};

std::string InstanceServer::generateUuid()
{
    const auto h = randomHex (16);
    return h.substr (0, 8) + "-" + h.substr (8, 4) + "-" + h.substr (12, 4) + "-" +
           h.substr (16, 4) + "-" + h.substr (20, 12);
}

std::string InstanceServer::generateToken()
{
    return randomHex (32);
}

std::filesystem::path InstanceServer::getDiscoveryDirectory()
{
    if (const char* overrideDir = std::getenv ("EFFECTOR_DISCOVERY_DIR"))
    {
        if (overrideDir[0] != '\0')
            return std::filesystem::path (overrideDir);
    }
    if (const char* localAppData = std::getenv ("LOCALAPPDATA"))
    {
        if (localAppData[0] != '\0')
            return std::filesystem::path (localAppData) / "EffectorIsCode" / "instances";
    }
    return std::filesystem::temp_directory_path() / "EffectorIsCode" / "instances";
}

InstanceServer::InstanceServer (std::string instanceId, InstanceHandlers handlers)
    : instanceId_ (instanceId.empty() ? generateUuid() : std::move (instanceId)),
      authToken_ (generateToken()),
      handlers_ (std::move (handlers)),
      impl_ (std::make_unique<Impl>())
{
    discoveryPath_ = getDiscoveryDirectory() / (instanceId_ + ".json");
}

InstanceServer::~InstanceServer()
{
    stop();
}

bool InstanceServer::verifyAuth (const std::string& authHeader) const
{
    const std::string expected = "Bearer " + authToken_;
    return authHeader == expected;
}

bool InstanceServer::start()
{
    if (running_.load())
        return true;

    auto& srv = impl_->server;

    // Each mixer slot owns a server. Leave one worker free during a DSP deploy.
    srv.new_task_queue = [] { return new httplib::ThreadPool (2); };

    auto requireAuth = [this] (const httplib::Request& req, httplib::Response& res) -> bool
    {
        if (! verifyAuth (req.get_header_value ("Authorization")))
        {
            res.status = 401;
            res.set_content (nlohmann::json { { "ok", false }, { "error", "Unauthorized" } }.dump(),
                             "application/json");
            return false;
        }
        return true;
    };

    srv.Get ("/health", [this, requireAuth] (const httplib::Request& req, httplib::Response& res)
    {
        if (! requireAuth (req, res)) return;
        nlohmann::json payload {
            { "ok", true },
            { "instance_id", instanceId_ },
            { "pid", currentPid() },
            { "port", port_.load() }
        };
        res.set_content (payload.dump(), "application/json");
    });

    srv.Get ("/state", [this, requireAuth] (const httplib::Request& req, httplib::Response& res)
    {
        if (! requireAuth (req, res)) return;
        try
        {
            auto data = handlers_.onGetState ? handlers_.onGetState (req.get_param_value ("summary") == "1") : nlohmann::json::object();
            res.set_content (data.dump(), "application/json");
        }
        catch (const std::exception& e)
        {
            res.status = 500;
            res.set_content (nlohmann::json { { "ok", false }, { "error", e.what() } }.dump(),
                             "application/json");
        }
    });

    srv.Post ("/deploy", [this, requireAuth] (const httplib::Request& req, httplib::Response& res)
    {
        if (! requireAuth (req, res)) return;
        try
        {
            auto body = nlohmann::json::parse (req.body);
            auto result = handlers_.onDeploy ? handlers_.onDeploy (body) : nlohmann::json { { "ok", false } };
            res.status = result.value ("ok", false) ? 200 : 422;
            res.set_content (result.dump(), "application/json");
        }
        catch (const std::exception& e)
        {
            res.status = 400;
            res.set_content (nlohmann::json { { "ok", false }, { "error", e.what() } }.dump(),
                             "application/json");
        }
    });

    srv.Post ("/params", [this, requireAuth] (const httplib::Request& req, httplib::Response& res)
    {
        if (! requireAuth (req, res)) return;
        try
        {
            auto body = nlohmann::json::parse (req.body);
            auto result = handlers_.onSetParams ? handlers_.onSetParams (body) : nlohmann::json { { "ok", false } };
            res.set_content (result.dump(), "application/json");
        }
        catch (const std::exception& e)
        {
            res.status = 400;
            res.set_content (nlohmann::json { { "ok", false }, { "error", e.what() } }.dump(),
                             "application/json");
        }
    });

    srv.Post ("/label", [this, requireAuth] (const httplib::Request& req, httplib::Response& res)
    {
        if (! requireAuth (req, res)) return;
        try
        {
            auto body = nlohmann::json::parse (req.body);
            auto result = handlers_.onSetLabel ? handlers_.onSetLabel (body) : nlohmann::json { { "ok", false } };
            res.set_content (result.dump(), "application/json");
        }
        catch (const std::exception& e)
        {
            res.status = 400;
            res.set_content (nlohmann::json { { "ok", false }, { "error", e.what() } }.dump(),
                             "application/json");
        }
    });

    const int boundPort = srv.bind_to_any_port ("127.0.0.1");
    if (boundPort <= 0)
        return false;

    port_.store (boundPort, std::memory_order_relaxed);
    running_.store (true, std::memory_order_release);

    serverThread_ = std::thread ([this]()
    {
        impl_->server.listen_after_bind();
    });

    srv.wait_until_ready();
    return srv.is_running();
}

void InstanceServer::stop()
{
    if (running_.exchange (false, std::memory_order_acq_rel))
    {
        if (impl_)
            impl_->server.stop();
        if (serverThread_.joinable())
            serverThread_.join();
    }
    removeDiscoveryFile();
}

void InstanceServer::publishDiscovery (const std::string& label,
                                       const std::string& trackName,
                                       const std::string& effectName,
                                       const std::string& theme)
{
    // Timer, editor and HTTP workers share the same temporary file.
    std::lock_guard<std::mutex> lock (impl_->discoveryMutex);
    const int p = port_.load (std::memory_order_relaxed);
    if (! running_.load() || p <= 0)
        return;

    std::error_code ec;
    std::filesystem::create_directories (discoveryPath_.parent_path(), ec);

    nlohmann::json doc {
        { "instance_id", instanceId_ },
        { "pid", currentPid() },
        { "host", "127.0.0.1" },
        { "port", p },
        { "token", authToken_ },
        { "label", label },
        { "track_name", trackName },
        { "effect_name", effectName },
        { "theme", theme },
        { "updated_at", isoUtcNow() }
    };

    auto tmpPath = discoveryPath_;
    tmpPath += ".tmp";
    {
        std::ofstream ofs (tmpPath, std::ios::binary | std::ios::trunc);
        if (! ofs.is_open())
            return;
        ofs << doc.dump (2);
        ofs.close();
        if (! ofs)
            return;
    }
    // Keep the previous manifest intact if replacement fails.
    std::filesystem::rename (tmpPath, discoveryPath_, ec);
}

void InstanceServer::removeDiscoveryFile()
{
    std::lock_guard<std::mutex> lock (impl_->discoveryMutex);
    std::error_code ec;
    std::filesystem::remove (discoveryPath_, ec);
    auto tmpPath = discoveryPath_;
    tmpPath += ".tmp";
    std::filesystem::remove (tmpPath, ec);
}

} // namespace eic
