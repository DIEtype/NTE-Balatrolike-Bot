#if defined(WITH_ENGINE) && WITH_ENGINE
#include "reflected_hand.hpp"
#endif
#include "activity.hpp"
#include "../native/host_channel.hpp"
#include "../native/runtime_paths.hpp"
#include <anomaly/sdk/services/ui_resources.h>
#include <memory>

using anomaly::sdk::StringView;
namespace {
constexpr char kVersion[]="1.2.10";
struct Panel {
    Activity activity;
    fs::path home;
    fs::path root;
    fs::path bundled_desktop;
    const AnomalyWindowServiceV1* windows{};
    AnomalyGenerationHandleV1 window{};
    std::string message;
};
AnomalyStatusV1 ANOMALY_CALL load(const AnomalyHostApiV1* api,void** ctx) {
    const AnomalyCoreServiceV1* core{};
    try {
        auto p=std::make_unique<Panel>();
        anomaly::sdk::Host host(api);
        core=host.Query<AnomalyCoreServiceV1>(ANOMALY_CORE_SERVICE_V1_ID).get();
        p->windows=host.Query<AnomalyWindowServiceV1>(ANOMALY_WINDOW_SERVICE_V1_ID).get();
        p->activity.host=api;
#if defined(WITH_ENGINE) && WITH_ENGINE
        p->activity.candidate_from_property = true;
        p->activity.candidate_hand_reader = [api](AnomalyGenerationHandleV1 handle, CandidateHand& hand) {
            return training::read_hand_property(api, handle, hand);
        };
#endif
        const auto module=training::module_directory();
        const auto package=training::package_directory(core);
        p->root=training::anomaly_root(package,module);
        p->home=training::training_home(p->root);
        p->activity.dir=training::host_channel(p->home/L"sessions/hosts");
        for (const auto& directory : {module,package}) {
            if (directory.empty()) continue;
            const auto desktop=directory/L"assets/desktop";
            if (fs::is_regular_file(desktop/L"bootstrap.exe") && fs::is_regular_file(desktop/L"desktop.zip")) {
                p->bundled_desktop=desktop;
                break;
            }
        }
        *ctx=p.release();
        return anomaly::sdk::Ok();
    } catch (const std::exception& error) {
        training::log_startup_error(core,error.what());
        return {ANOMALY_STATUS_V1_FAILED};
    }
}
AnomalyStatusV1 ANOMALY_CALL start(void* ctx) {
    auto& p=*static_cast<Panel*>(ctx);
    if (!p.windows) return anomaly::sdk::Ok();
    AnomalyWindowSpecV1 spec{sizeof(spec)};
    spec.id=StringView("trainer");
    spec.title=StringView("黑羽策略训练");
    spec.initial_width=325; spec.initial_height=125; spec.default_open=1;
    return p.windows->register_window(p.windows->user,&spec,&p.window);
}
AnomalyStatusV1 ANOMALY_CALL stop(void* ctx,uint32_t) {
    auto& p=*static_cast<Panel*>(ctx);
    try {p.activity.stop();} catch (...) {}
    if (p.window.id) return p.windows->release_window(p.windows->user,p.window);
    return anomaly::sdk::Ok();
}
void ANOMALY_CALL unload(void* ctx) {delete static_cast<Panel*>(ctx);}
void ANOMALY_CALL update(void* ctx,double) {
    auto& p=*static_cast<Panel*>(ctx);
    try {p.activity.update();} catch (...) {
        try {p.activity.stop();} catch (...) {p.activity.ticket.clear(); p.activity.request={}; p.activity.clicking=false;}
    }
}
void launch(Panel& p) {
    const bool bundled=!p.bundled_desktop.empty();
    auto exe=bundled ? p.bundled_desktop/L"bootstrap.exe" : p.home/L"python/pythonw.exe";
    if (!bundled && !fs::is_regular_file(exe)) exe=p.home/L".venv/Scripts/pythonw.exe";
    const auto script=p.home/L"app/execution/trainer/trainer_gui.py";
    if (!fs::is_regular_file(exe) || (!bundled && !fs::is_regular_file(script))) {
        p.message="训练器文件缺失，请重新部署";return;
    }
    fs::create_directories(p.activity.dir);
    const auto host=p.activity.dir.filename().wstring();
    std::wstring cmd=L"\""+exe.wstring()+L"\"";
    if (bundled) {
        cmd+=L" \""+p.home.wstring()+L"\" "+std::wstring(kVersion,kVersion+sizeof(kVersion)-1)+L" "+host;
        if (!p.root.empty()) cmd+=L" \""+p.root.wstring()+L"\"";
    } else {
        cmd+=L" -B -X utf8 \""+script.wstring()+L"\" --execution-only --host "+host;
    }
    STARTUPINFOW si{sizeof(si)}; PROCESS_INFORMATION pi{};
    if (!CreateProcessW(exe.c_str(),cmd.data(),nullptr,nullptr,FALSE,CREATE_NO_WINDOW,nullptr,p.home.c_str(),&si,&pi)) {
        p.message="无法启动训练器，Windows 错误 "+std::to_string(GetLastError());return;
    }
    CloseHandle(pi.hThread);CloseHandle(pi.hProcess);
    p.message="已请求打开桌面训练窗口";
}
void content(Panel& p,const AnomalyUiServiceV1* ui) {
    if (ui->button(ui->user,StringView("打开训练器"),180,36)) launch(p);
    if (!p.message.empty()) ui->text(ui->user,StringView(p.message));
}
void ANOMALY_CALL draw(void* ctx,const AnomalyUiServiceV1* ui) {
    if (!ui) return;
    auto& p=*static_cast<Panel*>(ctx);
    try {
        if (!p.window.id) {
            anomaly::sdk::UiWindow w(ui,"黑羽策略训练");
            if (w) content(p,ui);
            return;
        }
        AnomalyWindowStateV1 state{sizeof(state)};
        if (p.windows->state(p.windows->user,p.window,&state).code || !state.open) return;
        int32_t visible{};
        if (!p.windows->begin(p.windows->user,p.window,0,&visible).code) {
            if (visible) content(p,ui);
            p.windows->end(p.windows->user,p.window);
        }
    } catch (...) {p.message="无法打开训练器";}
}
}
ANOMALY_SDK_EXPORT AnomalyStatusV1 ANOMALY_CALL AnomalyPluginEntryV1(AnomalyPluginDescriptorV1* d) {
    if (!d || d->struct_size<sizeof(*d)) return {ANOMALY_STATUS_V1_INVALID_ARGUMENT};
    *d={sizeof(*d),ANOMALY_PLUGIN_API_V1_MAJOR,ANOMALY_PLUGIN_API_V1_MINOR,
        StringView("research.nte-balatrolike-trainer"),StringView("黑羽策略训练"),StringView("Research"),
        StringView(kVersion),load,start,stop,unload,update,draw};
    return anomaly::sdk::Ok();
}
