#pragma once
#include <anomaly/sdk/cpp.hpp>
#include <windows.h>
#pragma comment(lib,"user32.lib")
#include <algorithm>
#include <chrono>
#include <cctype>
#include <filesystem>
#include <fstream>
#include <functional>
#include <optional>
#include <sstream>
#include <string>
#include "candidate_hand.hpp"

namespace fs = std::filesystem;
using namespace std::chrono_literals;
inline long long utc_ms() {
    return std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::system_clock::now().time_since_epoch()).count();
}
inline std::string quoted_text(std::string_view value) {
    std::string s = "\"";
    for (unsigned char c : value) {
        if (c == '"' || c == '\\') s += '\\';
        if (c >= 32) s += static_cast<char>(c);
    }
    return s + '"';
}
inline void publish(const fs::path& path, std::string_view content) {
    fs::path tmp = path;
    tmp += L".tmp";
    std::ofstream out(tmp, std::ios::binary);
    out << content;
    out.close();
    if (!out || !MoveFileExW(tmp.c_str(), path.c_str(), MOVEFILE_REPLACE_EXISTING))
        throw std::runtime_error("publish failed");
}
inline bool in_activity(const AnomalyNteUiButtonSnapshotV1& b) {
    std::string path = std::string(b.window) + " " + b.owner + " " + b.path;
    std::transform(path.begin(),path.end(),path.begin(),[](unsigned char c){return static_cast<char>(std::tolower(c));});
    return path.find("balatro") != path.npos || path.find("citypaver") != path.npos;
}
inline bool matches_action(std::string_view op, std::string_view caption) {
    if (op == "skip") return caption == "跳过关卡" || caption == "跳关" || caption == "跳过本关"
                            || caption == "Skip Blind";
    return op == "swap" && (caption == "换牌" || caption == "确认换牌" || caption == "Discard");
}
inline bool hand_button_matches(std::string_view op, const AnomalyNteUiButtonSnapshotV1& b) {
    std::string_view caption(b.text), name(b.name);
    const auto first = caption.find_first_not_of(" \t\r\n");
    if (first == caption.npos) caption = {};
    else caption = caption.substr(first, caption.find_last_not_of(" \t\r\n") - first + 1);
    const bool settlement = caption == "结算" || caption == "开始结算" ||
                            caption == "进行结算" || caption == "Settle";
    const bool discard = matches_action("swap", caption);
    if (op == "settle") return settlement;
    if (op == "discard") return discard || (caption.empty() && name == "Btn_DiscardSelected");
    if (op == "play_selected") return name == "Btn_PlaySelected" && !settlement && !discard;
    return true;
}
inline uint64_t fingerprint(std::string_view text) {
    uint64_t h=14695981039346656037ull;
    for (unsigned char c:text) {h^=c;h*=1099511628211ull;}
    return h;
}
inline bool automatic_op(std::string_view op) {
    return op=="enter" || op=="route_skip" || op=="select_card" || op=="discard" ||
           op=="settle" || op=="clear" || op=="leave" || op=="buy_card" || op=="place" ||
           op=="reward" || op=="new_run" || op=="pack_done" || op=="choose_card" || op=="play_hand" || op=="play_selected";
}
inline bool pointed_op(std::string_view op) {
    return op=="at_enter" || op=="at_route_skip" || op=="at_select_card" || op=="at_inspect_offer" ||
           op=="at_buy_card" || op=="at_leave";
}
inline bool land_control(const AnomalyNteUiButtonSnapshotV1& b);
inline bool pointed_target(std::string_view op,const AnomalyNteUiButtonSnapshotV1& b) {
    if (!in_activity(b) || b.reasons || b.category!=ANOMALY_NTE_UI_BUTTON_CATEGORY_V1_CLICKABLE) return false;
    std::string name=b.name,scope=std::string(b.owner)+" "+b.path+" "+b.name;
    std::transform(scope.begin(),scope.end(),scope.begin(),[](unsigned char c){return static_cast<char>(std::tolower(c));});
    if (land_control(b) || name=="Btn_PlayAllHandCards" || scope.find("blindresultwidget")!=scope.npos ||
        scope.find("pausemenu")!=scope.npos || scope.find("shopheader")!=scope.npos) return false;
    if (op=="at_select_card") return name.find("BalatroLikeHandCardItem")!=name.npos;
    if (op=="at_enter" || op=="at_route_skip") return scope.find("blind")!=scope.npos || scope.find("chapter")!=scope.npos;
    return scope.find("shop")!=scope.npos || scope.find("store")!=scope.npos;
}
inline bool land_control(const AnomalyNteUiButtonSnapshotV1& b) {
    std::string s=std::string(b.path)+" "+b.owner+" "+b.name+" "+b.text;
    std::transform(s.begin(),s.end(),s.begin(),[](unsigned char c){return static_cast<char>(std::tolower(c));});
    for (auto word:{"买地","购买地","购地","购买土地","购买空地","扩建","购买地块","buy land","buy plot",
                    "buyland","buyplot","landpurchase","plotpurchase","shoptile","shopplot","landshop","plotshop"})
        if(s.find(word)!=s.npos)return true;
    return false;
}
struct OwnerObservation {
    std::optional<bool> same;
    const char* reason{"typed_objects_unavailable"};
    bool getters_called{};
};

// The owning view supplies live typed objects and its controller's SDK handle
// for this callback. The candidate must be chosen independently of GetOwner().
template<class Controller, class Component>
OwnerObservation compare_activity_owner(AnomalyGenerationHandleV1 local, AnomalyGenerationHandleV1 view_controller,
                                        Controller* controller, Component* candidate) {
    if (!local.id || local.id != view_controller.id || local.generation != view_controller.generation ||
        !controller || !controller->IsLocalController())
        return {{}, "local_controller_binding_unavailable"};
    if (!candidate) return {{}, "candidate_unavailable"};
    const auto* state = controller->GetHTPlayerState();
    const auto* owner = candidate->GetOwner();
    if (!state || !owner) return {{}, "null_getter_result", true};
    return {state == owner, "compared", true};
}
using ReadActivityOwner = std::function<OwnerObservation(AnomalyGenerationHandleV1)>;

struct Activity {
    fs::path dir;
    CandidateHandReader candidate_hand_reader;
    bool candidate_from_property{};
    bool candidate_fixture{};
    // Reflection collector handshake. The request leaves this tick; the reply
    // arrives in a later one, so the ticket stays open until it does.
    std::optional<CandidateHand> pending_hand;
    fs::path pending_status;
    std::chrono::steady_clock::time_point pending_deadline{};
    bool collector_pending{};
    const AnomalyHostApiV1* host{};
    const AnomalyNteUiButtonsServiceV1* ui{};
    const AnomalyNteUiButtonsServiceV1* current_service() const {
        auto* service = anomaly::sdk::Host(host)
            .Query<AnomalyNteUiButtonsServiceV1>(ANOMALY_NTE_UI_BUTTONS_SERVICE_V1_ID).get();
        return service && service->struct_size >= sizeof(AnomalyNteUiButtonsServiceV1) ? service : nullptr;
    }
    std::string ticket, op, target;
    long long expires{};
    uint64_t expected_frame{},expected_key{};
    POINT expected_cursor{};
    std::optional<RECT> card_rect;
    std::string cursor_detail;
    bool cursor_matches() {
        POINT point{};DWORD foreground{},under{};
        cursor_detail.clear();
        if (!GetPhysicalCursorPos(&point)) {cursor_detail="unreadable";return false;}
        GetWindowThreadProcessId(GetForegroundWindow(),&foreground);
        GetWindowThreadProcessId(WindowFromPhysicalPoint(point),&under);
        if (foreground!=GetCurrentProcessId()) cursor_detail="game_not_foreground";
        else if (under!=foreground) cursor_detail="different_window_at_point";
        else if (card_rect ? !PtInRect(&*card_rect,point) : point.x!=expected_cursor.x || point.y!=expected_cursor.y)
            cursor_detail=card_rect ? "outside_verified_card_rect" : "point_moved";
        return cursor_detail.empty();
    }
    bool clicking{};
    AnomalyGenerationHandleV1 request{};
    std::chrono::steady_clock::time_point next{};

    const char* local_player_status(const ReadActivityOwner& read_owner, OwnerObservation& ownership) const {
        anomaly::sdk::Host services(host);
        const auto* framework = services.Query<AnomalyUe5FrameworkServiceV1>(ANOMALY_UE5_FRAMEWORK_SERVICE_V1_ID).get();
        if (!framework || framework->struct_size < sizeof(*framework) || !framework->is_game_thread)
            return "game_thread_check_unavailable";
        if (!framework->is_game_thread(framework->user)) return "outside_game_thread";
        const auto* player = services.Query<AnomalyNtePlayerServiceV1>(ANOMALY_NTE_PLAYER_SERVICE_V1_ID).get();
        if (!player || player->struct_size < offsetof(AnomalyNtePlayerServiceV1, get_object_handles)
                + sizeof(player->get_object_handles) || !player->get_object_handles)
            return "player_handles_unavailable";
        AnomalyGenerationHandleV1 controller{};
        const auto status = player->get_object_handles(player->user, nullptr, &controller);
        if (status.code || !controller.id) return "local_controller_unavailable";
        ownership = read_owner ? read_owner(controller) : OwnerObservation{};
        return "local_controller_ready";
    }

    void complete(std::string_view state, const AnomalyNteUiButtonRequestSnapshotV1* snap=nullptr,
                  const OwnerObservation* ownership=nullptr, const CandidateHand* hand=nullptr) {
        std::ostringstream s;
        const char* source = op=="candidate_hand" ? (candidate_fixture ? "fixture.candidate_hand" : "black_feather.candidate_hand") :
                             op=="player_probe" ? "anomaly.nte.player" : "anomaly.nte.ui-buttons";
        s << "{\"source\":" << quoted_text(source)
          << ",\"ticket\":" << quoted_text(ticket)
          << ",\"op\":" << quoted_text(op) << ",\"status\":" << quoted_text(state)
          << ",\"at_ms\":" << utc_ms() << ",\"target\":" << quoted_text(target);
        if (ownership) {
            s << ",\"owner_match\":" << (ownership->same ? (*ownership->same ? "true" : "false") : "null")
              << ",\"owner_reason\":" << quoted_text(ownership->reason)
              << ",\"owner_getters_called\":" << (ownership->getters_called ? "true" : "false");
        }
        if (hand) {
            s << std::boolalpha << ",\"host\":" << quoted_text(dir.filename().string())
              << ",\"candidate_index\":" << hand->index << ",\"candidate_serial\":" << hand->serial
              << ",\"game_thread\":" << hand->game_thread << ",\"candidate_matched\":" << hand->candidate_matched
              << ",\"getter_resolved\":" << hand->getter_resolved
              << ",\"getter_called\":" << (!hand->from_property && !hand->from_reflection &&
                                            hand->state != HandReadState::not_called)
              << ",\"read_state\":" << quoted_text(hand_state_name(hand->state));
            if (hand->from_property)
                s << ",\"read_method\":\"component_property\",\"property_read\":" << hand->property_read;
            if (hand->from_reflection)
                s << ",\"read_method\":\"reflection_property\",\"property_read\":true"
                  << ",\"hand_file\":" << quoted_text(hand->artifact);
            if (hand->game_tick) s << ",\"game_tick\":" << *hand->game_tick;
            // A reflected hand lives in its own artifact; this receipt states
            // where it is instead of restating rows it did not parse.
            if (!hand->from_reflection &&
                (hand->state == HandReadState::success || hand->state == HandReadState::empty)) {
                s << ",\"hand\":[";
                for (size_t index=0; index<hand->cards.size(); ++index) {
                    const auto& card = hand->cards[index];
                    if (index) s << ',';
                    s << "{\"id\":" << quoted_text(card.instance_id) << ",\"card\":" << quoted_text(card.card_id);
                    if (hand->from_property) {
                        s << ",\"array_index\":" << index << '}';
                        continue;
                    }
                    s << ",\"bIsSelected\":" << card.selected << ",\"ShopFinalPrice\":" << card.shop_final_price
                      << ",\"AttachEffects\":[";
                    for (size_t i=0; i<card.attach_effects.size(); ++i) {
                        if (i) s << ',';
                        s << quoted_text(card.attach_effects[i]);
                    }
                    s << "]}";
                }
                s << ']';
            }
        }
        if (snap) s << ",\"host_status\":" << snap->status << ",\"outcome_flags\":" << snap->outcome
                    << ",\"catalog\":" << snap->catalog_sequence << ",\"invocations\":" << snap->invocations;
        if (state=="cursor_changed") s << ",\"cursor_reason\":" << quoted_text(cursor_detail);
        publish(dir/(ticket+".json"), s.str()+"}");
        ticket.clear(); target.clear(); request={}; clicking=false;
    }
    // The collector publishes a one-token status file next to its JSON
    // artifact, so this side never has to parse the evidence document.
    static bool read_status_token(const fs::path& path, std::string& token) {
        std::ifstream in(path, std::ios::binary);
        if (!in) return false;
        std::getline(in, token);
        while (!token.empty() && (token.back() == '\r' || token.back() == ' ' || token.back() == '\n'))
            token.pop_back();
        return !token.empty() && token.size() < 64 &&
            token.find_first_not_of("abcdefghijklmnopqrstuvwxyz_0123456789") == std::string::npos;
    }
    static HandReadState state_for_token(const std::string& token) {
        if (token == "ok") return HandReadState::success;
        if (token == "empty_hand") return HandReadState::empty;
        if (token == "candidate_changed" || token == "outside_game_thread" ||
            token.rfind("registry_", 0) == 0 || token.rfind("gobjects_", 0) == 0 ||
            token.rfind("object_", 0) == 0 || token.rfind("stale_", 0) == 0 ||
            token == "signature_service_unavailable" || token == "collector_timeout")
            return HandReadState::not_called;
        return HandReadState::parse_failed;
    }
    void request_collector(const CandidateHand& hand) {
        std::ostringstream text;
        text << ticket << ' ' << hand.index << ' ' << hand.serial << '\n';
        publish(dir / "hand" / "request.txt", text.str());
        pending_hand = hand;
        pending_status = dir / "hand" / (ticket + ".status");
        pending_deadline = std::chrono::steady_clock::now() + 1800ms;
        collector_pending = true;
    }
    void poll_collector() {
        std::string token;
        if (read_status_token(pending_status, token)) {
            CandidateHand hand = *pending_hand;
            hand.from_reflection = true;
            hand.artifact = ticket + ".json";
            hand.game_thread = true;
            hand.candidate_matched = true;
            hand.state = state_for_token(token);
            collector_pending = false;
            pending_hand.reset();
            complete(token, nullptr, nullptr, &hand);
            return;
        }
        if (std::chrono::steady_clock::now() < pending_deadline) return;
        CandidateHand hand = *pending_hand;
        hand.state = HandReadState::not_called;
        collector_pending = false;
        pending_hand.reset();
        complete("collector_timeout", nullptr, nullptr, &hand);
    }
    void stop() {
        if (request.id && ui && ui == current_service()) ui->cancel(ui->user,request);
        if (collector_pending) {collector_pending=false;pending_hand.reset();}
        if (!ticket.empty()) complete(clicking ? "click_outcome_unknown" : "stopped");
    }
    void update(const ReadActivityOwner& read_owner = {}) {
        auto clock=std::chrono::steady_clock::now();
        if (clock < next) return;
        next=clock + 200ms;
        if (!ticket.empty() && collector_pending) {poll_collector();return;}
        if (ticket.empty()) {
            // Claim once before invoking any host operation. Never replay an orphaned claim.
            auto inbox=dir/"request.txt", claimed=dir/"claimed.txt";
            if (!MoveFileExW(inbox.c_str(),claimed.c_str(),MOVEFILE_REPLACE_EXISTING)) return;
            std::ifstream in(claimed);
            std::string id, operation;
            long long deadline{};
            if (!(in>>id>>operation>>deadline) || id.size()!=32 ||
                id.find_first_not_of("0123456789abcdef")!=id.npos ||
                (operation!="player_probe" && operation!="candidate_hand" && operation!="scan" && operation!="swap" && operation!="skip" && !automatic_op(operation) && !pointed_op(operation))) return;
            if (fs::exists(dir/(id+".json"))) return;
            ticket=id; op=operation; expires=deadline;
            if (op=="play_hand") {complete("bulk_play_disabled");return;}
            if(automatic_op(op) && (!(in>>expected_frame>>expected_key) || !expected_key)) {complete("missing_selector");return;}
            if (op=="candidate_hand") {
                CandidateHand hand;
                hand.from_property = candidate_from_property;
                const char* status = "invalid_candidate";
                if (expires<=utc_ms() || expires>utc_ms()+6500) status="expired";
                else if ((in >> hand.index >> hand.serial) && hand.serial && (in >> std::ws).eof()) {
                    // The collector publishes into its own directory; when it is
                    // absent the receipt falls back to the in-process reader so
                    // the failure still names the real reason.
                    std::error_code error;
                    if (!candidate_fixture && fs::is_directory(dir/"hand", error)) {
                        request_collector(hand);
                        return;
                    }
                    status = inspect_candidate_hand(host, hand, candidate_hand_reader);
                }
                complete(status, nullptr, nullptr, &hand);
                return;
            }
            if (expires<=utc_ms() || expires>utc_ms()+6500) {complete("expired"); return;}
            if (op=="player_probe") {
                OwnerObservation ownership{{}, "local_controller_not_acquired"};
                const char* status = local_player_status(read_owner, ownership);
                complete(status, nullptr, &ownership);
                return;
            }
            ui = current_service();
            if (!ui) {complete("service_unavailable"); return;}
            if (pointed_op(op)) {
                card_rect.reset();
                if (!(in>>expected_cursor.x>>expected_cursor.y)) {complete("missing_selector");return;}
                in>>std::ws;
                if (op=="at_select_card" && !in.eof()) {
                    RECT area{};
                    if (!(in>>area.left>>area.top>>area.right>>area.bottom) || !PtInRect(&area,expected_cursor)) {
                        complete("missing_selector");return;
                    }
                    card_rect=area;
                }
                if (!cursor_matches()) {complete("cursor_changed");return;}
                if (!ui->request_pick || !ui->pick_hit_at || ui->request_pick(ui->user,&request).code) complete("pick_unavailable");
                return;
            }
            if (ui->request_scan(ui->user,&request).code) complete("scan_refused");
            return;
        }
        if (ui != current_service()) {
            complete(clicking ? "click_outcome_unknown" : "scan_unavailable");
            return;
        }
        if (utc_ms() >= expires) {stop_expired(); return;}
        AnomalyNteUiButtonRequestSnapshotV1 s{sizeof(s)};
        if (ui->request_snapshot(ui->user,request,&s).code) {
            complete(clicking ? "click_outcome_unknown":"scan_unavailable"); return;
        }
        if (s.state!=ANOMALY_NTE_UI_BUTTON_REQUEST_V1_COMPLETE) return;
        if (clicking) {complete(s.status==0 ? "ui_click_completed":"ui_click_refused",&s); return;}
        if (s.status) {complete("scan_failed",&s); return;}
        if (pointed_op(op)) {
            if (!cursor_matches()) {complete("cursor_changed",&s);return;}
            if (!s.hit_count || (s.outcome & ANOMALY_NTE_UI_BUTTON_OUTCOME_V1_TRUNCATED)) {complete("no_matching_control",&s);return;}
            AnomalyNteUiButtonSnapshotV1 first{sizeof(first)};
            if (ui->pick_hit_at(ui->user,request,0,&first).code || !pointed_target(op,first)) {
                complete("no_matching_control",&s);return;
            }
            for (uint32_t i=1;i<s.hit_count;++i) {
                AnomalyNteUiButtonSnapshotV1 other{sizeof(other)};
                if (ui->pick_hit_at(ui->user,request,i,&other).code || other.depth>=first.depth) {
                    complete("ambiguous_control",&s);return;
                }
            }
            target=std::string(first.window)+"/"+first.owner+"/"+first.name+" "+first.text;
            AnomalyNteUiButtonClickRequestV1 click{sizeof(click),0,first.button};
            if (ui->request_click(ui->user,&click,&request).code) {complete("click_refused");return;}
            clicking=true;return;
        }
        AnomalyNteUiButtonsStatusV1 catalog{sizeof(catalog)};
        if (ui->status(ui->user,&catalog).code || s.catalog_sequence!=catalog.catalog_sequence ||
            (catalog.flags & ANOMALY_NTE_UI_BUTTONS_STATUS_V1_TRUNCATED)) {complete("incomplete_catalog"); return;}
        std::ostringstream rows;
        int hits=0, seen=0;
        AnomalyGenerationHandleV1 hit{};
        for (uint32_t i=0; i<catalog.button_count; ++i) {
            AnomalyNteUiButtonSnapshotV1 b{sizeof(b)};
            if (ui->button_at(ui->user,s.catalog_sequence,i,&b).code) {complete("catalog_changed");return;}
            if (b.category==ANOMALY_NTE_UI_BUTTON_CATEGORY_V1_HIDDEN || !in_activity(b)) continue;
            if (seen++) rows << ',';
            auto identity=quoted_text(b.window)+","+quoted_text(b.owner)+","+quoted_text(b.path)+","+
                          quoted_text(b.name)+","+quoted_text(b.text);
            auto key=fingerprint(identity);
            rows << "{\"window\":" << quoted_text(b.window) << ",\"owner\":" << quoted_text(b.owner)
                 << ",\"path\":" << quoted_text(b.path) << ",\"name\":" << quoted_text(b.name)
                 << ",\"text\":" << quoted_text(b.text) << ",\"category\":" << b.category
                 << ",\"key\":\"" << key << "\",\"reasons\":" << b.reasons << ",\"land\":" << (land_control(b)?"true":"false") << '}';
            if (b.category==ANOMALY_NTE_UI_BUTTON_CATEGORY_V1_CLICKABLE && !b.reasons && !land_control(b) &&
                std::string_view(b.name)!="Btn_PlayAllHandCards" &&
                !(std::string_view(b.owner)=="BlindResultWidget" && std::string_view(b.name)=="Button_Exit") &&
                (matches_action(op,b.text) || (automatic_op(op) && key==expected_key &&
                hand_button_matches(op,b) &&
                (op!="new_run" || (std::string_view(b.owner)=="BlindResultWidget" && std::string_view(b.name)=="Button_Continue")
                 || std::string_view(b.text)=="新的一局" || std::string_view(b.text)=="再来一局" || std::string_view(b.text)=="重新开局"
                 || std::string_view(b.text)=="重新开始挑战" || std::string_view(b.text)=="New Run") &&
                ((op=="buy_card")== (std::string_view(b.text).starts_with("购买") || std::string_view(b.text).starts_with("Buy ")))))) {
                ++hits; hit=b.button; target=std::string(b.window)+"/"+b.name+" "+b.text;
            }
        }
        auto frame=fingerprint(rows.str());
        publish(dir/(ticket+".catalog.json"),"{\"source\":\"anomaly.nte.ui-buttons\",\"trainer_protocol\":2,\"card_hit_rect\":true,\"frame\":\""+std::to_string(frame)+"\",\"at_ms\":"+
                std::to_string(utc_ms())+",\"sequence\":"+std::to_string(s.catalog_sequence)+",\"controls\":["+rows.str()+"]}");
        if (op=="scan") {complete("catalog_saved",&s);return;}
        if (automatic_op(op) && frame!=expected_frame) {complete("catalog_changed",&s);return;}
        if (hits!=1) {complete(hits?"ambiguous_control":"no_matching_control",&s);return;}
        if (utc_ms() >= expires) {complete("expired"); return;}
        AnomalyNteUiButtonClickRequestV1 click{sizeof(click),0,hit};
        if (ui->request_click(ui->user,&click,&request).code) {complete("click_refused");return;}
        clicking=true;
    }
    void stop_expired() {
        if (request.id && ui) ui->cancel(ui->user,request);
        complete(clicking ? "click_outcome_unknown" : "expired");
    }
};
