import {
  addEventListener,
  callable,
  definePlugin,
  removeEventListener,
  routerHook,
  toaster,
} from "@decky/api";
import {
  DialogButton,
  DropdownItem,
  Field,
  Focusable,
  Menu,
  MenuItem,
  ModalRoot,
  Navigation,
  ToggleField,
  PanelSection,
  PanelSectionRow,
  QuickAccessTab,
  Router,
  TextField,
  afterPatch,
  appDetailsClasses,
  createReactTreePatcher,
  findInReactTree,
  findModuleExport,
  showContextMenu,
  showModal,
  staticClasses,
} from "@decky/ui";
import { CSSProperties, useEffect, useLayoutEffect, useRef, useState } from "react";
import { Ask, AskCard, ghostBtn, primaryBtn } from "./asks";
import { Icon, IconName, toolIcon } from "./icons";
import { Markdown } from "./markdown";
import { SetupCard, SignInBanner, SignOutRow, UpdateRow, onAuthEvent, pluginVersion, useSignedOut } from "./setup";
import { SignInCard, installSignInBridge, pendingSignIns, qrDataUrl } from "./signin";
import { CSS, THEMES, ThemeId, installFonts, themeById, themeVars, v } from "./theme";

type Kind = "user" | "assistant" | "tool" | "tool_error" | "done" | "error" | "info" | "perm";
interface Entry {
  kind: Kind;
  text: string;
  name?: string;
  detail?: string;
  image?: boolean;
  ok?: boolean;
  ts: number;
}

interface UsageWindow {
  utilization?: number;
  resetsAt?: number;
}
interface Usage {
  status?: string;
  unifiedWindows?: { five_hour?: UsageWindow; seven_day?: UsageWindow };
}

type Mode = "ask" | "edits" | "plan" | "auto" | "trust";
type Model = "default" | "opus" | "fable" | "sonnet" | "haiku";

interface State {
  history: Entry[];
  running: boolean;
  asks: Ask[];
  usage: Usage | null;
  mode: Mode;
  model: Model;
  theme: ThemeId;
  voice: Voice;
  can_speak: boolean;
  speaking: boolean;
  remote_url: string | null;
  ptt: Ptt;
}

type Ptt = string; // "l4r4", "off", or a recorded "m:<low>:<high>" combo

type Voice = "off" | "voice" | "always";

const getState = callable<[], State>("get_state");
const uiLog = callable<[msg: string], boolean>("ui_log");
const logUi = (msg: string) => void uiLog(msg).catch(() => {});
const holdGameInput = callable<[id: string, on: boolean], string>("hold_game_input");
const send = callable<[prompt: string, context: Record<string, string>, screenshot: string | null, spoken: boolean], boolean>("send");
const setVoiceCall = callable<[voice: Voice], boolean>("set_voice");
const stopSpeaking = callable<[], boolean>("stop_speaking");
const setPttCall = callable<[chord: Ptt], boolean>("set_ptt");
const setDictateCall = callable<[chord: Ptt], boolean>("set_dictate");
const captureChord = callable<[role: string], { spec?: string; label?: string; error?: string }>("capture_chord");
const captionState = callable<[visible: boolean], boolean>("caption_state");
interface ChatItem {
  id: string;
  title?: string;
  game?: string;
  appid?: number;
  updated?: number;
  current?: boolean;
}
const listChats = callable<[], ChatItem[]>("list_chats");
const openChatCall = callable<[id: string], boolean>("open_chat");
const deleteChat = callable<[id: string], boolean>("delete_chat");
const setGameThreads = callable<[on: boolean], boolean>("set_game_threads");
const batteryStatus = callable<[], string | null>("battery_status");
interface Job {
  unit: string;
  state: string;
  sub: string;
  description: string;
}
const listJobs = callable<[], Job[]>("list_jobs");
const cancelJob = callable<[unit: string], boolean>("cancel_job");
const answerCall = callable<[id: string, decision: string, answers: Record<string, string> | null], boolean>("answer");
const setModeCall = callable<[mode: Mode], boolean>("set_mode");
const setModelCall = callable<[model: Model], boolean>("set_model");
const setThemeCall = callable<[theme: ThemeId], boolean>("set_theme");
const remoteCall = callable<[enabled: boolean], { url?: string; error?: string }>("remote");
const snap = callable<[], { path?: string; error?: string }>("snap");
const voiceAvailable = callable<[], boolean>("voice_available");
const micStart = callable<[], { ok?: boolean; error?: string }>("mic_start");
const micStop = callable<[], { text?: string; error?: string }>("mic_stop");
const stop = callable<[], boolean>("stop");
const smootherCall = callable<[context: Record<string, string>], boolean>("smoother");
const perfCheckCall = callable<[context: Record<string, string>], boolean>("perf_check");
const teachSliderCall = callable<[target: number], { ok?: boolean; value?: number; routes?: string[]; error?: string }>("teach_fps_slider");

/** Settings > Teach the FPS slider (v1.0.16): for 30 seconds the backend watches every Steam page
 *  (the Quick Access menu has its own) while the user moves the frame-limit slider, then saves what
 *  the slider changed. Any number works; 43 is just easy to spot. */
let teaching = false;
async function teachFpsSlider() {
  if (teaching) return;
  teaching = true;
  toaster.toast({ title: "Teach the FPS slider", body: "Open Quick Access > Performance and move the Framerate Limit slider to 43 (or any number) within 30 seconds.", duration: 8000 } as any);
  try {
    const r = await teachSliderCall(43);
    toaster.toast(r.ok
      ? { title: "FPS slider learned", body: `Saw the slider go to ${r.value}. When Claude sets an FPS cap, the slider follows now.` }
      : { title: "Didn't learn the slider", body: r.error ?? "Try again." });
  } finally {
    teaching = false;
  }
}
const newChat = callable<[], boolean>("new_chat");

const CHAT_ROUTE = "/claude-chat";

const PRESETS: { icon: IconName; text: string }[] = [
  { icon: "capture", text: "What's happening on my screen?" },
  { icon: "gauge", text: "Make this game run cooler and last longer" },
  { icon: "gamepad", text: "Recommend something to play tonight" },
];

// --- store ------------------------------------------------------------------------------
// Module-level so events keep arriving while no view is open.

let history: Entry[] = [];
let running = false;
let streaming = ""; // the reply Claude is typing right now
let asks: Ask[] = [];
let usage: Usage | null = null;
let mode: Mode = "ask";
let model: Model = "default";
let theme: ThemeId = "claude";
let voice: Voice = "voice";
let canSpeak = false;
let speaking = false;
let pttChord: Ptt = "l4r4";
let dictateChord: Ptt = "l5r5";
let pttLabel = "L4 + R4";
let dictateLabel = "L5 + R5";
let deviceName = "Steam Deck"; // the handheld the backend detected (Steam Deck or Legion Go S)
let popup: "caption" | "toast" | "both" = "caption"; // how a hold-to-ask answer shows over a game
let pttToasted = false; // the current hold-to-ask answer has been sent as a Steam notification
let gameThreads = true;
let chatGame: string | null = null;
let remoteUrl: string | null = null;
let notice = "";
let viewers = 0; // open views; toasts only when nobody is looking
let shot: string | null = null; // screenshot waiting to go with the next message
let mic: "off" | "rec" | "busy" = "off";
let autoSend = false; // send the transcript as soon as recording stops (Look & ask)
let micTarget: ((t: string) => void) | null = null; // where the transcript goes; null = send it
let hasVoice = false;
let chatDraft: ((t: string) => void) | null = null; // the full chat page's composer
const subscribers = new Set<() => void>();
const notify = () => subscribers.forEach((f) => f());

function applyState(s: State) {
  history = s.history;
  running = s.running;
  asks = s.asks ?? [];
  usage = s.usage ?? null;
  mode = s.mode ?? "ask";
  model = s.model ?? "default";
  theme = s.theme ?? "claude";
  voice = s.voice ?? "voice";
  canSpeak = !!s.can_speak;
  speaking = !!s.speaking;
  pttChord = s.ptt ?? "l4r4";
  dictateChord = (s as any).dictate ?? "l5r5";
  pttLabel = (s as any).ptt_label ?? pttLabel;
  gameThreads = (s as any).game_threads ?? true;
  chatGame = (s as any).chat_game ?? null;
  dictateLabel = (s as any).dictate_label ?? dictateLabel;
  remoteUrl = s.remote_url ?? null;
  deviceName = (s as any).device_name ?? deviceName;
  popup = (s as any).popup ?? popup;
  if (Array.isArray((s as any).chord_presets)) CHORD_PRESETS = (s as any).chord_presets;
  if (Array.isArray((s as any).shared_with_games)) SHARED_WITH_GAMES = new Set((s as any).shared_with_games);
}

/** `counts`: whether this view means the user is looking at Claude (so no toasts). The in-game
 *  caption is always mounted, so it doesn't count; otherwise no toast would ever show. */
function useStore(counts = true) {
  const [, setTick] = useState(0);
  useEffect(() => {
    const f = () => setTick((t) => t + 1);
    subscribers.add(f);
    if (counts) viewers++;
    getState().then((s) => {
      applyState(s);
      notify();
    });
    return () => {
      subscribers.delete(f);
      if (counts) viewers--;
      // v1.0.21: an approval that came while the panel was open pops up once it closes.
      if (counts && viewers === 0) {
        if (panelAsk && asks.some((a) => a.id === panelAsk)) {
          // Closed without answering: the approval keeps waiting in the panel; Y1 + A / Y1 + B still answer it.
          logUi(`approval ${panelAsk.slice(-6)}: Quick Access menu closed while it still waits; Y1 + A or Y1 + B still answers it`);
          panelAsk = null;
        }
        setTimeout(() => showWaitingAsks("panel closed"), 300);
      }
    };
  }, []);
}

const lastAssistant = () => [...history].reverse().find((e) => e.kind === "assistant");

function onEntry(entry: Entry) {
  history = [...history, entry];
  if (entry.kind !== "user") streaming = "";
  notice = "";
  if (!viewers && ptt === "idle" && (entry.kind === "done" || entry.kind === "error")) {
    toaster.toast({
      title: entry.kind === "error" ? "Claude hit a problem" : "Claude replied",
      body: (entry.kind === "error" ? entry.text : lastAssistant()?.text ?? entry.text).slice(0, 160),
      icon: <Icon name="spark" size={20} stroke={2.4} color={themeById(theme).accent} />,
      onClick: openChatFromToast,
    });
  }
  notify();
}

// --- permission pop-up: Allow/Deny right where you are, over the game too ------------------------
let askPopup = localStorage.getItem("claude-ask-popup") !== "off";
const askModals = new Map<string, { Close: () => void }>();

function closeAskModal(id: string) {
  askModals.get(id)?.Close();
  askModals.delete(id);
}

/** Asks Steam to draw its UI over the game and take the controller, for as long as the pop-up is up. */
function OverGameWithInput() {
  const hook = compositionHook();
  hook?.(2 /* Overlay: Steam UI over the game, with input */, "ClaudeAsk");
  return null;
}

/** Nothing is allowed unless Allow is pressed: focus starts on Deny, B denies, and closing the
 *  pop-up any other way leaves the card waiting in the Claude panel. */
function AskPopup({ ask }: { ask: Ask }) {
  const title = ask.title || ask.description || `Use ${ask.tool}`;
  const decide = (d: "allow" | "deny") => {
    closeAskModal(ask.id);
    answer(ask.id, d);
  };
  return (
    <ModalRoot bDisableBackgroundDismiss bHideCloseIcon onCancel={() => decide("deny")} onEscKeypress={() => decide("deny")}>
      {Router.MainRunningApp && <OverGameWithInput />}
      <Root>
        <Stack gap={12}>
          <div style={{ display: "flex", gap: "10px", alignItems: "center", color: v("accent") }}>
            <Icon name="shield" size={20} />
            <span style={{ fontSize: "13px", fontWeight: 600, textTransform: "uppercase", letterSpacing: ".05em" }}>Claude needs your OK</span>
          </div>
          <div style={{ fontSize: "18px", fontWeight: 600, color: v("text") }}>{title}</div>
          {ask.reason && <div style={{ fontSize: "14px", color: v("body") }}>{ask.reason}</div>}
          {ask.summary && (
            <div style={{ fontFamily: v("mono"), fontSize: "12px", color: v("body"), background: v("sunken"), borderRadius: v("r-sm"), padding: "8px 10px", whiteSpace: "pre-wrap", wordBreak: "break-all", maxHeight: "120px", overflow: "hidden" }}>
              {ask.summary}
            </div>
          )}
          <Focusable style={{ display: "flex", gap: "10px" }}>
            <DialogButton className="cd-btn" style={{ ...ghostBtn, flex: 1 }} onClick={() => decide("deny")} {...({ autoFocus: true } as any)}>
              Deny
            </DialogButton>
            <DialogButton className="cd-btn" style={{ ...primaryBtn, flex: 1 }} onClick={() => decide("allow")}>
              Allow
            </DialogButton>
          </Focusable>
        </Stack>
      </Root>
    </ModalRoot>
  );
}

function openAskModal(ask: Ask) {
  if (askModals.has(ask.id)) return;
  try {
    const m = showModal(<AskPopup ask={ask} />, undefined, { bNeverPopOut: true, fnOnClose: () => askModals.delete(ask.id) } as any);
    askModals.set(ask.id, m);
  } catch (e) {
    console.warn("Claude: permission pop-up failed", e);
  }
}

/** Approvals shown over the game (v1.0.16): the modal in v1.0.15 stayed behind the game on the Legion
 *  Go S, so over a game the approval draws like the answer caption does (a global component with
 *  Steam's over-game hook), asking for controller input while it's up. */
let overGameAsks: string[] = [];

function AskOverGame() {
  useStore(false);
  const ask = asks.find((a) => a.kind === "tool" && overGameAsks.includes(a.id));
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    // Focus starts on Deny, so nothing is allowed without pressing Allow.
    const t = setTimeout(() => box.current?.querySelector<HTMLElement>("[data-cd-deny]")?.focus(), 60);
    return () => clearTimeout(t);
  }, [ask?.id]);
  const ready = useButtonsReady(ask);
  const inMenu = !!ask && panelAsk === ask.id;
  const showing = !!ask && askPopup && !inMenu;
  useStoreComposition(2 /* Overlay with input */, showing, `approval ${ask?.id.slice(-6) ?? ""}`);
  useEffect(() => {
    if (!ask || !askPopup) return;
    compositionDiag();
    const id = ask.id;
    logUi(`approval ${id.slice(-6)}: ${panelAsk === id ? "in the Quick Access menu" : `over-game card drawn (${compositionHook() ? "over-game hook" : compositionStore() ? "Steam's store" : "no hook or store"})`}`);
    // The game gets no controller input while the card is up, so Y1 + A only answers it.
    holdGameInput(id, true).then((m) => logUi(`approval ${id.slice(-6)}: ${m}`)).catch((e) => logUi(`approval ${id.slice(-6)}: hold input failed: ${e}`));
    return () => {
      logUi(`approval ${id.slice(-6)}: over-game card removed (${asks.some((a) => a.id === id) ? "still waiting" : "answered"})`);
      void holdGameInput(id, false).catch(() => {});
    };
  }, [ask?.id]);
  if (!ask || !askPopup || inMenu) return null;
  const title = ask.title || ask.description || `Use ${ask.tool}`;
  const decide = (d: "allow" | "deny") => {
    overGameAsks = overGameAsks.filter((x) => x !== ask.id);
    answer(ask.id, d);
  };
  return (
    <Root style={{ position: "fixed", inset: 0, zIndex: 100000, display: "flex", alignItems: "center", justifyContent: "center", background: "rgba(0,0,0,.45)" }}>
      <OverGameWithInput />
      <div ref={box} className="cd-card" style={{ width: "min(560px, calc(100vw - 48px))", boxSizing: "border-box", background: v("bg"), border: `1px solid ${v("line")}`, borderRadius: v("r"), padding: "18px 20px", boxShadow: "0 12px 40px rgba(0,0,0,.55)" }}>
        <Stack gap={12}>
          <div style={{ display: "flex", gap: "10px", alignItems: "center", color: v("accent") }}>
            <Icon name="shield" size={20} />
            <span style={{ fontSize: "13px", fontWeight: 600, textTransform: "uppercase", letterSpacing: ".05em" }}>Claude needs your OK</span>
          </div>
          <div style={{ fontSize: "18px", fontWeight: 600, color: v("text") }}>{title}</div>
          {ask.reason && <div style={{ fontSize: "14px", color: v("body") }}>{ask.reason}</div>}
          {ask.summary && (
            <div style={{ fontFamily: v("mono"), fontSize: "12px", color: v("body"), background: v("sunken"), borderRadius: v("r-sm"), padding: "8px 10px", whiteSpace: "pre-wrap", wordBreak: "break-all", maxHeight: "120px", overflow: "hidden" }}>
              {ask.summary}
            </div>
          )}
          <Focusable style={{ display: "flex", gap: "10px" }} {...({ onCancel: () => decide("deny"), onCancelButton: () => decide("deny") } as any)}>
            <DialogButton className="cd-btn" style={{ ...ghostBtn, flex: 1 }} onClick={() => decide("deny")} {...({ autoFocus: true, "data-cd-deny": "1" } as any)}>
              Deny
            </DialogButton>
            <DialogButton className="cd-btn" style={{ ...primaryBtn, flex: 1 }} onClick={() => decide("allow")}>
              Allow
            </DialogButton>
          </Focusable>
          <div style={{ fontSize: "13px", color: v("body"), fontWeight: 600 }}>{ready ? "Ready: hold Y1 and press A to allow, or Y1 and B to deny." : "One moment before the buttons answer…"}</div>
          <div style={{ fontSize: "12px", color: v("dim") }}>You can also answer in the Claude panel.</div>
        </Stack>
      </div>
    </Root>
  );
}

/** Shows one approval pop-up, over the game or as a Steam dialog; false (with the reason logged) if not now. */
function popAsk(ask: Ask, why: string): boolean {
  // Over a game the pop-up always shows, even with the Claude panel open: answering either one closes
  // both. Without a game, an open panel already shows the card, so the dialog waits until it closes.
  const inGame = !!Router.MainRunningApp;
  const skip = !askPopup ? "pop-up turned off in Settings (Permission pop-up)" : ask.kind !== "tool" ? `${ask.kind} stays in the panel` : !inGame && viewers ? `Claude panel is open (${viewers} view${viewers > 1 ? "s" : ""}), pop-up waits until it closes` : "";
  if (skip) {
    logUi(`approval ${ask.id.slice(-6)} (${why}): no pop-up, ${skip}`);
    return false;
  }
  if (Router.MainRunningApp) {
    if (!overGameAsks.includes(ask.id)) overGameAsks = [...overGameAsks, ask.id];
    logUi(`approval ${ask.id.slice(-6)} (${why}): pop-up shown over the game`);
  } else {
    openAskModal(ask);
    logUi(`approval ${ask.id.slice(-6)} (${why}): pop-up shown as a dialog`);
  }
  return true;
}

/** Approvals still waiting that haven't popped up yet (they came while the panel was open). */
function showWaitingAsks(why: string) {
  if (viewers && !Router.MainRunningApp) return;
  let shown = 0;
  for (const a of asks) {
    if (a.kind !== "tool" || overGameAsks.includes(a.id) || askModals.has(a.id)) continue;
    if (popAsk(a, why)) shown++;
    if (Router.MainRunningApp && !compositionHook() && !panelAsk && why !== "panel closed") openAskInMenu(a, why);
  }
  if (shown) notify();
}

/** The controller buttons answer a card only 1.5 s after it appears (backend APPROVAL_GUARD_S), so
 *  a press meant for the previous card can't answer it. True once they do. */
const APPROVAL_GUARD_MS = 1500;
function useButtonsReady(ask?: Ask): boolean {
  const since = ask ? ((ask as any).ts ? (ask as any).ts * 1000 : Date.now()) : 0;
  const [ready, setReady] = useState(() => !!ask && Date.now() - since >= APPROVAL_GUARD_MS);
  useEffect(() => {
    if (!ask) return;
    const left = APPROVAL_GUARD_MS - (Date.now() - since);
    setReady(left <= 0);
    if (left <= 0) return;
    const t = setTimeout(() => setReady(true), left);
    return () => clearTimeout(t);
  }, [ask?.id]);
  return ready;
}

/** v1.0.21-test8: on the Legion, Steam's over-game hook isn't found, so the pop-up over the game only
 *  showed while a notification kept Steam's layer up, and Kevin asked for no notifications while an
 *  approval waits. So there, the approval opens the Quick Access menu on Claude's panel instead: Steam
 *  shows it over the game and takes the controller, so the game gets nothing. Deny has focus first,
 *  B denies, Y1 + A allows, and the menu closes by itself once the approval is answered. */
let panelAsk: string | null = null;

function openAskInMenu(ask: Ask, why: string) {
  panelAsk = ask.id;
  reopenPanel();
  logUi(`approval ${ask.id.slice(-6)} (${why}): shown in the Quick Access menu over the game (no over-game hook)`);
  notify();
}

function closeAskInMenu(id: string) {
  if (panelAsk !== id) return;
  panelAsk = null;
  const next = asks.find((a) => a.kind === "tool" && overGameAsks.includes(a.id));
  if (next && Router.MainRunningApp) {
    openAskInMenu(next, "next");
    return;
  }
  try {
    Navigation.CloseSideMenus();
  } catch {}
  logUi(`approval ${id.slice(-6)}: Quick Access menu closed, back to the game`);
}

function PanelAsk() {
  const ask = asks.find((a) => a.id === panelAsk);
  const ready = useButtonsReady(ask);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const t = setTimeout(() => box.current?.querySelector<HTMLElement>("[data-cd-hint]")?.focus(), 80);
    return () => clearTimeout(t);
  }, [ask?.id]);
  if (!ask) return null;
  const title = ask.title || ask.description || `Use ${ask.tool}`;
  return (
    <PanelSection>
      <div ref={box} style={{ background: v("sunken"), border: `1px solid ${v("accent")}`, borderRadius: v("r"), padding: "12px 14px" }}>
        <Stack gap={10}>
          <div style={{ display: "flex", gap: "8px", alignItems: "center", color: v("accent") }}>
            <Icon name="shield" size={18} />
            <span style={{ fontSize: "12px", fontWeight: 600, textTransform: "uppercase", letterSpacing: ".05em" }}>Claude needs your OK</span>
          </div>
          <div style={{ fontSize: "16px", fontWeight: 600, color: v("text") }}>{title}</div>
          {ask.reason && <div style={{ fontSize: "13px", color: v("body") }}>{ask.reason}</div>}
          {/* Focus starts on this hint, not on a button: a plain A does nothing, so Y1 + A can't also
              press the focused button (the chord and Steam's A would race). Tap or move down to the buttons. */}
          <Focusable {...({ onCancel: () => answer(ask.id, "deny"), onCancelButton: () => answer(ask.id, "deny") } as any)}>
            <DialogButton className="cd-btn" style={{ ...ghostBtn, width: "100%", border: "none", fontSize: "13px" }} onClick={() => {}} {...({ autoFocus: true, "data-cd-hint": "1" } as any)}>
              {ready ? "Ready: hold Y1 and press A to allow, or Y1 and B to deny" : "One moment before the buttons answer…"}
            </DialogButton>
          </Focusable>
          <Focusable style={{ display: "flex", gap: "8px" }} {...({ onCancel: () => answer(ask.id, "deny"), onCancelButton: () => answer(ask.id, "deny") } as any)}>
            <DialogButton className="cd-btn" style={{ ...ghostBtn, flex: 1 }} onClick={() => answer(ask.id, "deny")} {...({ "data-cd-deny": "1" } as any)}>
              Deny
            </DialogButton>
            <DialogButton className="cd-btn" style={{ ...primaryBtn, flex: 1 }} onClick={() => answer(ask.id, "allow")}>
              Allow
            </DialogButton>
          </Focusable>
          <div style={{ fontSize: "12px", color: v("dim") }}>B denies. You can also tap Allow or Deny.</div>
        </Stack>
      </div>
    </PanelSection>
  );
}

function onAsk(ask: Ask) {
  asks = [...asks.filter((a) => a.id !== ask.id), ask];
  logUi(`approval ${ask.id.slice(-6)} arrived: ${ask.kind} ${ask.tool}, Claude views open ${viewers}, ${Router.MainRunningApp ? "game running" : "no game"}, pop-up setting ${askPopup ? "on" : "off"}`);
  // Tool approvals (like FPS or TDP changes) pop up where you are; questions and plans stay in the panel.
  // Over a game they draw like the answer caption; elsewhere they open as a Steam dialog. If the panel
  // is open, the pop-up waits until it closes (showWaitingAsks).
  const overGame = popAsk(ask, "new") && !!Router.MainRunningApp;
  // No notification for an approval over a game (Kevin: they kept opening and closing while it waited).
  if (overGame && ask.kind === "tool" && !compositionHook() && !panelAsk) openAskInMenu(ask, "new");
  if ((!viewers || ptt !== "idle") && !overGame) {
    toaster.toast({
      title: ask.kind === "question" ? "Claude has a question" : ask.kind === "plan" ? "Claude has a plan" : "Claude needs your OK",
      body: ask.kind === "question" ? ask.questions?.[0]?.question ?? "" : ask.title || ask.description || ask.summary,
      icon: <Icon name="shield" size={20} color={themeById(theme).accent} />,
      onClick: openChatFromToast,
    });
  }
  notify();
}

const handlers: [string, (x: any) => void][] = [
  ["claude_event", onEntry],
  ["claude_delta", (t: string) => ((streaming += t), (notice = ""), notify())],
  ["claude_status", (r: boolean) => ((running = r), r || ((streaming = ""), (notice = "")), notify())],
  ["claude_ask", onAsk],
  ["claude_ask_done", (id: string) => ((asks = asks.filter((a) => a.id !== id)), (overGameAsks = overGameAsks.filter((x) => x !== id)), closeAskModal(id), closeAskInMenu(id), logUi(`approval ${id.slice(-6)}: done, pop-up closed`), notify())],
  ["claude_usage", (u: Usage) => ((usage = u), notify())],
  ["claude_notice", (t: string) => ((notice = t), notify())],
  ["claude_mode", (m: Mode) => ((mode = m), notify())],
  ["claude_model", (m: Model) => ((model = m), notify())],
  ["claude_speaking", (on: boolean) => ((speaking = on), notify())],
  ["claude_ptt", (e: any) => onPtt(e)],
  ["claude_chat", () => getState().then((st) => (applyState(st), (streaming = ""), notify()))],
  ["claude_auth", (e: { signed_in: boolean }) => (e?.signed_in || ((usage = null), (remoteUrl = null), notify()), onAuthEvent(e))],
  ["claude_setup", (e: any) => e?.done && !e.error && voiceAvailable().then((ok) => ((hasVoice = ok), notify()))],
];

// --- actions -----------------------------------------------------------------------------

function answer(id: string, decision: "allow" | "always" | "deny", answers?: Record<string, string>) {
  asks = asks.filter((a) => a.id !== id);
  closeAskModal(id);
  notify();
  answerCall(id, decision, answers ?? null);
}

/** The TDP line for Claude's context: Steam's main TDP switch where it has one (the Legion Go S; the
 *  profile's copy there stays off at 15 W), otherwise the game's profile (v1.0.21). */
function tdpSteam(): string | null {
  const ss = (window as any).settingsStore;
  const st = ss?.m_ClientSettings || ss?.clientSettings || ss?.settings || {};
  if (st.steamos_tdp_limit_enabled === undefined) return null;
  return st.steamos_tdp_limit_enabled ? String(st.steamos_tdp_limit) : "off";
}

function tdpContext(p: any): string {
  const ss = (window as any).settingsStore;
  const st = ss?.m_ClientSettings || ss?.clientSettings || ss?.settings || {};
  if (st.steamos_tdp_limit_enabled !== undefined) return st.steamos_tdp_limit_enabled ? `TDP ${st.steamos_tdp_limit}W` : "no TDP limit";
  return p.is_tdp_limit_enabled ? `TDP ${p.tdp_limit}W` : "no TDP limit";
}

/** Deck status Claude gets with every message, so "this game" just works. */
function deckContext(): Record<string, string> {
  const ctx: Record<string, string> = {};
  try {
    const app = Router.MainRunningApp;
    ctx["Running game"] = app ? `${app.display_name} (appid ${app.appid})` : "none";
    // The Legion's Steam keeps the FPS cap and TDP in its client settings, which load long before the
    // performance store does after a Decky restart (v1.0.21), so read those first.
    const p = (window as any).SystemPerfStore?.msgSettingsPerApp;
    const ss = (window as any).settingsStore;
    const st = ss?.m_ClientSettings || ss?.clientSettings || ss?.settings || {};
    const tdp = tdpSteam();
    if (tdp != null) ctx["_tdp"] = tdp;
    const fps =
      st.gamescope_enable_app_target_framerate === true
        ? st.gamescope_disable_framelimit !== false ? "no FPS cap" : `FPS cap ${st.gamescope_app_target_framerate}`
        : p ? (p.is_fps_limit_enabled ? `FPS cap ${p.fps_limit}` : "no FPS cap") : null;
    const parts = [fps, p ? `refresh ${p.display_refresh_manual_hz}Hz` : null, p || tdp != null ? tdpContext(p || {}) : null].filter(Boolean);
    if (parts.length) ctx["Performance"] = parts.join(", ");
  } catch (e) {
    console.warn("Claude: deck context failed", e);
  }
  return ctx;
}

async function submit(text: string, spoken = false) {
  if (!text.trim() && !shot) return;
  const s = shot;
  shot = null;
  notify();
  await send(text, deckContext(), s, spoken);
}

/** Make it smoother: Claude checks the game's performance and looks up recommended settings. */
async function makeSmoother() {
  await smootherCall(deckContext());
}

/** Reopen the Quick Access menu on Decky's tab, where this plugin stays the active panel. */
function reopenPanel() {
  Navigation.OpenQuickAccessMenu(QuickAccessTab.Decky);
  try {
    (window as any).DeckyPluginLoader?.deckyState?.setActivePlugin("Claude");
  } catch {
    // older Decky: the tab still opens, one tap away
  }
}

/** Close the menu so the game is visible, capture it, then come back. */
async function captureScreen(): Promise<boolean> {
  Navigation.CloseSideMenus();
  await new Promise((r) => setTimeout(r, 700));
  const r = await snap();
  reopenPanel();
  if (r.path) shot = r.path;
  else toaster.toast({ title: "Screenshot failed", body: r.error ?? "unknown error" });
  notify();
  return !!r.path;
}

async function startMic() {
  const r = await micStart().catch((e) => ({ error: String(e), ok: false }));
  if (r.error) {
    toaster.toast({ title: "Microphone unavailable", body: r.error });
    autoSend = false;
  } else mic = "rec";
  notify();
}

/** Stop recording; returns the transcript. */
async function finishMic(): Promise<string | null> {
  mic = "busy";
  notify();
  const r = await micStop().catch((e) => ({ error: String(e), text: undefined }));
  mic = "off";
  notify();
  if (r.error) toaster.toast({ title: "Voice input failed", body: r.error });
  else if (!r.text) toaster.toast({ title: "Didn't catch that", body: "Try again a little closer to the mic." });
  return r.text || null;
}

/** Start or finish talking. The transcript goes to `onText` (a composer) or is sent straight away. */
async function toggleMic(onText?: (t: string) => void) {
  if (mic === "busy") return;
  if (mic === "off") {
    micTarget = onText ?? null;
    return startMic();
  }
  const text = await finishMic();
  const go = autoSend;
  const target = micTarget;
  autoSend = false;
  micTarget = null;
  if (!text) {
    if (go) shot = null;
    notify();
    return;
  }
  if (go || !target) submit(text, true);
  else target(text);
}

/** Look & ask: grab the game screen, then listen. The question sends itself when you stop talking. */
async function lookAndAsk() {
  if (!(await captureScreen())) return;
  if (hasVoice) {
    autoSend = true;
    micTarget = null;
    await startMic();
  }
}

async function startOver() {
  await newChat();
  history = [];
  streaming = "";
  asks = [];
  remoteUrl = null;
  notify();
}

function openChat() {
  Navigation.Navigate(CHAT_ROUTE);
  Navigation.CloseSideMenus();
}

/** From a toast: Steam runs its own click action first, so navigate just after it. */
function openChatFromToast() {
  setTimeout(openChat, 250);
}

async function continueOnPhone() {
  if (remoteUrl) return showPhoneQr(remoteUrl);
  toaster.toast({ title: "Claude", body: "Linking this chat to the Claude app…" });
  const r = await remoteCall(true);
  if (!r.url) {
    toaster.toast({ title: "Couldn't link your phone", body: r.error ?? "Remote Control isn't available." });
    return;
  }
  remoteUrl = r.url;
  notify();
  showPhoneQr(r.url);
}

const remoteDebugStatus = callable<[], { on?: boolean; ip?: string | null; user?: string; has_password?: boolean; error?: string }>("remote_debug_status");

type SshState = { on?: boolean; enabled?: boolean; ip?: string | null; user?: string; has_password?: boolean; setup_line?: string; setup_konsole?: string; setup_pc?: string | null; error?: string; needs_setup?: boolean };
const setRemoteDebug = callable<[on: boolean], SshState>("set_remote_debug");

/** Settings > Remote debug (SSH), testing only (v1.0.19). The plugin isn't root; after a one-time
 *  Konsole line (a polkit rule for sshd start and stop only), this switch works from Game Mode. */
function RemoteDebugRow() {
  const [st, setSt] = useState<SshState>({});
  const [copied, setCopied] = useState(false);
  const refresh = () => remoteDebugStatus().then((r) => setSt(r as SshState), () => setSt({ error: "unavailable" }));
  useEffect(() => { refresh(); }, []);
  const user = st.user ?? "deck";
  const desc = st.on
    ? `On. From your PC: ssh ${user}@${st.ip ?? "this handheld's address"}. Turn it off when you're done testing.${st.enabled ? " It also starts at boot; run sudo systemctl disable sshd once in Konsole to stop that." : ""}`
    : "For testing only. Opens SSH on your home network so a PC can watch Steam live. Off stops it.";
  return (
    <>
      <PanelSectionRow>
        <ToggleField label="Remote debug (SSH)" description={desc} checked={!!st.on}
          onChange={async (on) => {
            const r = await setRemoteDebug(on);
            setSt(r);
            if (r.error && !r.needs_setup) toaster.toast({ title: "Remote debug", body: `Couldn't turn it ${on ? "on" : "off"}: ${r.error}` });
          }} />
      </PanelSectionRow>
      {st.needs_setup && (st.setup_konsole || st.setup_line) && (() => {
        // SSH already running: the easiest way is from the PC over SSH (v1.0.20). Otherwise Konsole.
        const viaPc = !!(st.on && st.setup_pc);
        const cmd = viaPc ? st.setup_pc! : st.setup_konsole ?? st.setup_line!;
        const how = viaPc
          ? "SSH is already on, so the easiest way is from your PC: open a terminal there and run this. Type your Legion password when asked."
          : `In Desktop Mode, open Konsole${st.has_password ? "" : ", run passwd once to set a password"}, then run this and type your password.`;
        return (
          <PanelSectionRow>
            <Field label="One-time setup" description={`${how} It lets Claude Deck start and stop SSH only, nothing else. Then tap I ran it and use the switch.${viaPc && st.setup_konsole ? ` Or in Konsole: ${st.setup_konsole}` : ""}`} childrenLayout="below">
              <div style={{ fontFamily: v("mono"), fontSize: "12px", background: v("sunken"), borderRadius: v("r-sm"), padding: "8px 10px", wordBreak: "break-all", userSelect: "text" }}>{cmd}</div>
              <Focusable flow-children="horizontal" style={{ display: "flex", gap: "8px", marginTop: "8px" }}>
                <DialogButton className="cd-btn" style={{ ...ghostBtn, padding: "0 14px" }} onClick={() => copyText(cmd).then((ok) => ok && setCopied(true))}>{copied ? "Copied" : "Copy command"}</DialogButton>
                <DialogButton className="cd-btn" style={{ ...ghostBtn, padding: "0 14px" }} onClick={refresh}>I ran it</DialogButton>
              </Focusable>
            </Field>
          </PanelSectionRow>
        );
      })()}
    </>
  );
}

const buildReportCall = callable<[], { text?: string; path?: string; changes?: number; uploaded?: string; upload_error?: string; error?: string }>("build_report");
const setReportTokenCall = callable<[token: string], { ok?: boolean; error?: string }>("set_report_token");
const reportTokenStatus = callable<[], { configured: boolean; repo: string }>("report_token_status");
const reportTokenFromPhone = callable<[], { url?: string; error?: string }>("report_token_from_phone");

/** Settings > Report uploads: paste the GitHub token for the private reports repo, from the phone
 *  (QR code to a one-time page on the home Wi-Fi) or here. */
async function reportUploads() {
  const st = await reportTokenStatus().catch(() => ({ configured: false, repo: "" }));
  const phone = await reportTokenFromPhone().catch(() => ({ error: "unavailable" } as { url?: string; error?: string }));
  const qr = phone.url ? qrDataUrl(phone.url) : null;
  const Body = () => {
    const [tok, setTok] = useState("");
    const [msg, setMsg] = useState(st.configured ? "Uploads are on." : "Uploads are off.");
    return (
      <div className="cd-root" style={{ ...(themeVars(themeById(theme)) as CSSProperties), display: "flex", gap: "20px", alignItems: "flex-start" }}>
        {qr && <img src={qr} style={{ width: "170px", height: "170px", imageRendering: "pixelated", background: "#fff", borderRadius: "12px", padding: "6px" }} />}
        <div style={{ flex: 1, display: "flex", flexDirection: "column", gap: "10px" }}>
          <div style={{ fontFamily: v("display"), fontSize: "22px", fontWeight: 500 }}>Report uploads</div>
          <div style={{ fontSize: "13px", color: v("dim"), lineHeight: 1.5 }}>
            Send report uploads to your private repo {st.repo}. {qr ? "Scan with your phone and paste your GitHub token there, or paste it below." : "Paste your GitHub token below."} It needs Contents: Read and write on that repo only, and it stays on this handheld. {msg}
          </div>
          <TextField label="GitHub token" bIsPassword value={tok} onChange={(e: any) => setTok(e.target.value)} />
          <Focusable flow-children="horizontal" style={{ display: "flex", gap: "8px" }}>
            <DialogButton className="cd-btn" style={primaryBtn} onClick={async () => {
              const r = await setReportTokenCall(tok);
              setTok("");
              setMsg(r.ok ? "Saved. Uploads are on." : r.error ?? "Couldn't save it.");
            }}>Save</DialogButton>
            {st.configured && (
              <DialogButton className="cd-btn" style={ghostBtn} onClick={async () => { await setReportTokenCall(""); setMsg("Removed. Uploads are off."); }}>Remove token</DialogButton>
            )}
            <DialogButton className="cd-btn" style={ghostBtn} onClick={() => modal.Close()}>Close</DialogButton>
          </Focusable>
        </div>
      </div>
    );
  };
  // A token saved from the phone page: close this window and say so (v1.0.17).
  const onDrop = (e: { phase?: string; ok?: boolean; error?: string }) => {
    if (e?.phase !== "done") return;
    if (e.ok) {
      removeEventListener("claude_token_drop", onDrop as any);
      modal.Close();
      toaster.toast({ title: "Report token saved", body: "Uploads are on. Send report uploads to your private reports repo now." });
    } else {
      toaster.toast({ title: "Token not saved", body: e.error ?? "That didn't look like a GitHub token. Try again from Report uploads." });
    }
  };
  addEventListener("claude_token_drop", onDrop as any);
  const modal = showModal(
    <ModalRoot onCancel={() => modal.Close()} onEscKeypress={() => modal.Close()}>
      <Body />
    </ModalRoot>,
    undefined,
    { fnOnClose: () => removeEventListener("claude_token_drop", onDrop as any) } as any,
  );
}

/** Copy text: Steam's own clipboard call first (Game Mode), then the browser's, then the old way. */
async function copyText(text: string): Promise<boolean> {
  try {
    const sys: any = (SteamClient as any)?.System;
    if (typeof sys?.CopyToClipboard === "function") {
      await sys.CopyToClipboard(text);
      return true;
    }
  } catch { /* try the next way */ }
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch { /* try the next way */ }
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand("copy");
    ta.remove();
    return ok;
  } catch {
    return false;
  }
}

/** Settings > Send report (v1.0.16): one tap builds the report (the performance change log, a fresh
 *  performance check and the FPS slider teaching), copies it to the clipboard and saves it as a file.
 *  Nothing is uploaded; tokens and personal details are left out. */
async function sendReport() {
  toaster.toast({ title: "Building the report", body: "Running a performance check first. This takes a few seconds." });
  const r = await buildReportCall();
  if (!r.text) {
    toaster.toast({ title: "Couldn't build the report", body: r.error ?? "Try again." });
    return;
  }
  const copied = await copyText(r.text);
  if (r.uploaded) {
    toaster.toast({ title: "Report uploaded", body: `Saved to your private reports repo${copied ? " and copied" : ""}.` });
    return;
  }
  if (copied) {
    toaster.toast({ title: r.upload_error ? "Report copied, not uploaded" : "Report copied",
      body: r.upload_error ? `Upload failed: ${r.upload_error}` : `Paste it anywhere. Also saved to ${r.path}.`, duration: r.upload_error ? 9000 : undefined } as any);
    return;
  }
  // The clipboard didn't take it: show the report with a Copy button, and the file it's saved to.
  const text = r.text;
  const Body = () => {
    const [copied, setCopied] = useState(false);
    return (
      <div className="cd-root" style={{ ...(themeVars(themeById(theme)) as CSSProperties), display: "flex", flexDirection: "column", gap: "12px" }}>
        <div style={{ fontFamily: v("display"), fontSize: "22px", fontWeight: 500 }}>Claude Deck report</div>
        <div style={{ fontSize: "13px", color: v("dim"), lineHeight: 1.5 }}>
          {r.changes ?? 0} recent performance changes, a fresh performance check and the FPS slider teaching. Nothing was
          uploaded, and tokens and personal details are left out. Copy it and paste it where you want it. Saved to {r.path}.
        </div>
        <pre style={{ fontFamily: v("mono"), fontSize: "11px", color: v("body"), background: v("sunken"), borderRadius: v("r-sm"), padding: "8px 10px", maxHeight: "260px", overflow: "auto", whiteSpace: "pre-wrap", wordBreak: "break-all", margin: 0 }}>
          {text.length > 6000 ? text.slice(0, 6000) + "\n…" : text}
        </pre>
        <Focusable flow-children="horizontal" style={{ display: "flex", gap: "8px" }}>
          <DialogButton className="cd-btn" style={primaryBtn} onClick={() => copyText(text).then((ok) => ok && setCopied(true))}>
            <Icon name="check" size={16} />
            {copied ? "Copied" : "Copy report"}
          </DialogButton>
          <DialogButton className="cd-btn" style={ghostBtn} onClick={() => modal.Close()}>
            <Icon name="x" size={16} />
            Close
          </DialogButton>
        </Focusable>
      </div>
    );
  };
  const modal = showModal(
    <ModalRoot onCancel={() => modal.Close()} onEscKeypress={() => modal.Close()}>
      <Body />
    </ModalRoot>,
  );
}

function showPhoneQr(url: string) {
  const qr = qrDataUrl(url);
  const modal = showModal(
    <ModalRoot onCancel={() => modal.Close()} onEscKeypress={() => modal.Close()}>
      <div className="cd-root" style={{ ...(themeVars(themeById(theme)) as CSSProperties), display: "flex", gap: "24px", alignItems: "center" }}>
        {qr && <img src={qr} style={{ width: "200px", height: "200px", imageRendering: "pixelated", background: "#fff", borderRadius: "12px", padding: "6px" }} />}
        <div>
          <div style={{ fontFamily: v("display"), fontSize: "24px", fontWeight: 500, marginBottom: "8px" }}>Continue on your phone</div>
          <div style={{ fontSize: "14px", color: v("dim"), marginBottom: "14px", lineHeight: 1.5 }}>
            Scan with your phone's camera. The chat opens in the Claude app and stays live here; approvals work from either.
          </div>
          <Focusable flow-children="horizontal" style={{ display: "flex", gap: "8px" }}>
            <DialogButton className="cd-btn" style={primaryBtn} onClick={() => modal.Close()}>
              <Icon name="check" size={16} />
              Done
            </DialogButton>
            <DialogButton
              className="cd-btn"
              style={ghostBtn}
              onClick={async () => {
                await remoteCall(false);
                remoteUrl = null;
                notify();
                modal.Close();
              }}
            >
              <Icon name="x" size={16} />
              Unlink
            </DialogButton>
          </Focusable>
        </div>
      </div>
    </ModalRoot>,
  );
}

function ago(ts?: number) {
  if (!ts) return "";
  const m = (Date.now() / 1000 - ts) / 60;
  if (m < 1) return "just now";
  if (m < 60) return `${Math.round(m)} min ago`;
  if (m < 1440) return `${Math.round(m / 60)} h ago`;
  return `${Math.round(m / 1440)} d ago`;
}

function ChatsList({ close }: { close: () => void }) {
  const [chats, setChats] = useState<ChatItem[] | null>(null);
  useEffect(() => {
    listChats().then(setChats);
  }, []);
  return (
    <div className="cd-root" style={{ ...(themeVars(themeById(theme)) as CSSProperties), display: "flex", flexDirection: "column", gap: "10px", minWidth: "560px" }}>
      <div style={{ fontFamily: v("display"), fontSize: "22px" }}>Chats</div>
      {chats === null ? (
        <div style={{ color: v("dim") }}>Loading…</div>
      ) : chats.length === 0 ? (
        <div style={{ color: v("dim") }}>No past chats yet.</div>
      ) : (
        <Focusable style={{ display: "flex", flexDirection: "column", gap: "6px", maxHeight: "60vh", overflowY: "auto" }}>
          {chats.map((c) => (
            <Focusable key={c.id} flow-children="horizontal" style={{ display: "flex", gap: "8px", alignItems: "center" }}>
              <DialogButton
                className="cd-btn"
                style={{ ...ghostBtn, flex: 1, height: "auto", minHeight: "48px", padding: "8px 14px", textAlign: "left", background: c.current ? v("surface2") : "transparent" }}
                onClick={async () => {
                  await openChatCall(c.id);
                  close();
                  openChat();
                }}
              >
                <span style={{ color: c.game ? v("accent") : v("dim") }}>
                  <Icon name={c.game ? "gamepad" : "spark"} size={16} />
                </span>
                <div style={{ minWidth: 0, flex: 1 }}>
                  <div style={{ whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>{c.title || "Chat"}</div>
                  <div style={{ fontSize: "12px", color: v("dim") }}>
                    {[c.game, c.current ? "current" : ago(c.updated)].filter(Boolean).join(" · ")}
                  </div>
                </div>
              </DialogButton>
              {!c.current && (
                <DialogButton
                  className="cd-btn"
                  style={{ ...iconBtn, width: "40px", height: "40px" }}
                  onClick={() => deleteChat(c.id).then(() => setChats((cur) => (cur ?? []).filter((x) => x.id !== c.id)))}
                >
                  <Icon name="x" size={16} />
                </DialogButton>
              )}
            </Focusable>
          ))}
        </Focusable>
      )}
    </div>
  );
}

function showChats() {
  const modal = showModal(
    <ModalRoot onCancel={() => modal.Close()} onEscKeypress={() => modal.Close()}>
      <ChatsList close={() => modal.Close()} />
    </ModalRoot>,
  );
}

// --- options -------------------------------------------------------------------------------

const MODES: { id: Mode; label: string; icon: IconName; desc: string }[] = [
  { id: "ask", label: "Ask first", icon: "shield", desc: "Approve anything risky with a card." },
  { id: "edits", label: "Accept edits", icon: "pencil", desc: "File edits run without asking; commands still ask." },
  { id: "plan", label: "Plan first", icon: "plan", desc: "Claude proposes a plan before changing anything." },
  { id: "auto", label: "Auto", icon: "auto", desc: "Claude's safety check approves routine actions." },
  { id: "trust", label: "Full trust", icon: "bolt", desc: "Nothing asks. Hard blocks (sudo, disk wipes) still apply." },
];
const MODELS: { id: Model; label: string; desc: string }[] = [
  { id: "default", label: "Default", desc: "Claude Code's recommended model." },
  { id: "fable", label: "Fable", desc: "Most capable; slowest, uses the most of your limit." },
  { id: "opus", label: "Opus", desc: "Very capable and quicker." },
  { id: "sonnet", label: "Sonnet", desc: "Fast and easy on your usage limit." },
  { id: "haiku", label: "Haiku", desc: "Quickest, for simple questions." },
];
const modeInfo = (m: Mode) => MODES.find((x) => x.id === m) ?? MODES[0];
const modelInfo = (m: Model) => MODELS.find((x) => x.id === m) ?? MODELS[0];

function chooseMode(m: Mode) {
  mode = m;
  notify();
  setModeCall(m);
}

function chooseModel(m: Model) {
  if (m === model) return;
  const prev = model;
  model = m;
  notify();
  setModelCall(m).then((ok) => {
    if (!ok) {
      model = prev;
      notify();
    }
    toaster.toast({ title: "Claude", body: ok ? `Now using ${modelInfo(m).label}` : `Couldn't switch to ${modelInfo(m).label}` });
  });
}

function chooseVoice(x: Voice) {
  voice = x;
  if (x === "off") speaking = false;
  notify();
  setVoiceCall(x);
}

function chooseTheme(t: ThemeId) {
  theme = t;
  notify();
  setThemeCall(t);
}

function menu<T extends string>(label: string, items: { id: T; label: string }[], current: T, pick: (id: T) => void) {
  return (e: any) =>
    showContextMenu(
      <Menu label={label}>
        {items.map((i) => (
          <MenuItem key={i.id} onSelected={() => pick(i.id)}>
            {i.id === current ? "●  " : "    "}
            {i.label}
          </MenuItem>
        ))}
      </Menu>,
      e?.currentTarget ?? window,
    );
}

// --- building blocks ---------------------------------------------------------------------------

function Root({ children, style }: { children: any; style?: CSSProperties }) {
  return (
    <div className="cd-root" style={{ ...(themeVars(themeById(theme)) as CSSProperties), ...style }}>
      <style>{CSS}</style>
      {children}
    </div>
  );
}

function Spark({ size = 18, busy }: { size?: number; busy?: boolean }) {
  return (
    <span className={busy ? "cd-think" : undefined} style={{ display: "inline-flex", color: v("accent") }}>
      <Icon name="spark" size={size} stroke={2.4} />
    </span>
  );
}

function Avatar() {
  return (
    <div
      style={{
        width: "28px",
        height: "28px",
        flexShrink: 0,
        borderRadius: v("r-sm"),
        background: v("surface"),
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        marginTop: "2px",
      }}
    >
      <Spark size={16} />
    </div>
  );
}

const iconBtn: CSSProperties = {
  boxSizing: "border-box",
  width: "40px",
  height: "40px",
  minWidth: 0,
  padding: 0,
  borderRadius: v("r-sm"),
  background: "transparent",
  color: v("dim"),
  display: "flex",
  alignItems: "center",
  justifyContent: "center",
  border: "none",
};

const pill: CSSProperties = {
  boxSizing: "border-box",
  height: "36px",
  minWidth: 0,
  width: "auto",
  padding: "0 12px",
  borderRadius: v("r-pill"),
  border: `1px solid ${v("line")}`,
  background: v("surface"),
  color: v("text"),
  fontSize: "13px",
  fontFamily: v("font"),
  display: "flex",
  alignItems: "center",
  gap: "8px",
};

function UsageRing({ w }: { w?: UsageWindow }) {
  if (w?.utilization == null) return null;
  const pct = Math.round(w.utilization * 100);
  const c = 2 * Math.PI * 14;
  const color = pct >= 90 ? v("err") : pct >= 75 ? v("warn") : v("accent");
  return (
    <div style={{ display: "flex", alignItems: "center", gap: "8px" }} aria-label={`Session usage ${pct} percent`}>
      <svg width="28" height="28" viewBox="0 0 36 36">
        <circle cx="18" cy="18" r="14" fill="none" stroke={v("surface2")} strokeWidth="4" />
        <circle
          cx="18"
          cy="18"
          r="14"
          fill="none"
          stroke={color}
          strokeWidth="4"
          strokeLinecap="round"
          strokeDasharray={`${(c * Math.min(pct, 100)) / 100} ${c}`}
          transform="rotate(-90 18 18)"
          style={{ transition: "stroke-dasharray .5s" }}
        />
      </svg>
      <span style={{ fontSize: "12px", color: v("dim"), lineHeight: 1.2 }}>
        {pct}%<br />
        session
      </span>
    </div>
  );
}

function resetLabel(ts?: number) {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  const hrs = (d.getTime() - Date.now()) / 3.6e6;
  if (hrs < 0) return "";
  return hrs < 24
    ? `resets ${d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}`
    : `resets ${d.toLocaleDateString([], { weekday: "short" })}`;
}

function Meter({ label, w }: { label: string; w?: UsageWindow }) {
  if (w?.utilization == null) return null;
  const pct = Math.round(w.utilization * 100);
  const color = pct >= 90 ? v("err") : pct >= 75 ? v("warn") : v("accent");
  return (
    <div>
      <div style={{ display: "flex", justifyContent: "space-between", fontSize: "12px", color: v("dim") }}>
        <span>
          {label} · {pct}%
        </span>
        <span>{resetLabel(w.resetsAt)}</span>
      </div>
      <div style={{ height: "5px", borderRadius: "3px", background: v("surface2"), marginTop: "5px" }}>
        <div style={{ width: `${Math.min(pct, 100)}%`, height: "100%", borderRadius: "3px", background: color, transition: "width .5s" }} />
      </div>
    </div>
  );
}

// --- conversation model -----------------------------------------------------------------------

type Block = { t: "say"; e: Entry } | { t: "steps"; items: Entry[] } | { t: "note"; e: Entry };
interface Turn {
  user?: Entry;
  blocks: Block[];
}

/** Split history into turns: a user message, then Claude's text and grouped tool steps. */
function toTurns(entries: Entry[]): Turn[] {
  const turns: Turn[] = [];
  let cur: Turn = { blocks: [] };
  const flush = () => {
    if (cur.user || cur.blocks.length) turns.push(cur);
  };
  for (const e of entries) {
    if (e.kind === "user") {
      flush();
      cur = { user: e, blocks: [] };
    } else if (e.kind === "tool" || e.kind === "perm" || e.kind === "tool_error") {
      const last = cur.blocks[cur.blocks.length - 1];
      if (last?.t === "steps") last.items.push(e);
      else cur.blocks.push({ t: "steps", items: [e] });
    } else if (e.kind === "assistant") cur.blocks.push({ t: "say", e });
    else if (e.kind === "error" || e.kind === "info") cur.blocks.push({ t: "note", e });
  }
  flush();
  return turns;
}

function StepsRow({ items, live }: { items: Entry[]; live: boolean }) {
  const [open, setOpen] = useState(false);
  const steps = items.filter((i) => i.kind === "tool");
  const failed = items.some((i) => i.kind === "tool_error" || (i.kind === "perm" && !i.ok));
  const label = steps[steps.length - 1]?.text || "Working";
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
      <DialogButton
        className="cd-btn"
        style={{ ...pill, alignSelf: "flex-start", maxWidth: "100%", background: v("sunken"), color: v("body"), height: "34px", borderRadius: v("r-sm") }}
        onClick={() => setOpen(!open)}
      >
        {live ? <Spark size={15} busy /> : <Icon name={failed ? "alert" : "check"} size={15} color={failed ? v("warn") : v("ok")} />}
        <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>{label}</span>
        {steps.length > 1 && <span style={{ color: v("faint"), whiteSpace: "nowrap" }}>· {steps.length} steps</span>}
        <Icon name={open ? "chevronDown" : "chevronRight"} size={14} color={v("faint")} />
      </DialogButton>
      {open && (
        <div className="cd-fade" style={{ display: "flex", flexDirection: "column", gap: "2px", paddingLeft: "6px" }}>
          {items.map((i, n) => (
            <Focusable key={n} onActivate={() => {}} className="cd-focus-soft" style={{ display: "flex", gap: "10px", alignItems: "flex-start", padding: "5px 6px" }}>
              <span style={{ color: i.kind === "tool" ? v("dim") : i.ok ? v("ok") : v("warn"), marginTop: "2px" }}>
                <Icon name={i.kind === "tool" ? toolIcon(i.name) : i.ok ? "check" : "alert"} size={14} />
              </span>
              <div style={{ minWidth: 0, flex: 1 }}>
                <div style={{ fontSize: "13px", color: i.kind === "tool" ? v("body") : i.ok ? v("dim") : v("warn") }}>{i.text}</div>
                {i.detail && i.detail !== i.text && (
                  <div style={{ fontFamily: v("mono"), fontSize: "11.5px", color: v("faint"), overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {i.detail}
                  </div>
                )}
              </div>
            </Focusable>
          ))}
        </div>
      )}
    </div>
  );
}

function UserBubble({ e }: { e: Entry }) {
  return (
    <Focusable onActivate={() => {}} className="cd-msg" style={{ display: "flex", justifyContent: "flex-end" }}>
      <div
        style={{
          maxWidth: "70%",
          background: v("surface2"),
          color: v("text"),
          borderRadius: `${v("r")} ${v("r")} 6px ${v("r")}`,
          padding: "10px 16px",
          whiteSpace: "pre-wrap",
          wordBreak: "break-word",
          display: "flex",
          gap: "8px",
          alignItems: "flex-start",
        }}
      >
        {e.image && (
          <span style={{ color: v("accent"), marginTop: "3px" }}>
            <Icon name="capture" size={15} />
          </span>
        )}
        {e.text}
      </div>
    </Focusable>
  );
}

function Note({ e }: { e: Entry }) {
  if (e.kind === "info") return <div style={{ textAlign: "center", fontSize: "12px", color: v("faint"), padding: "2px 0" }}>{e.text}</div>;
  return (
    <div
      style={{ display: "flex", gap: "10px", alignItems: "flex-start", color: v("err"), fontSize: "13.5px", background: v("sunken"), borderRadius: v("r-sm"), padding: "10px 12px" }}
    >
      <Icon name="alert" size={16} />
      <span style={{ color: v("body"), wordBreak: "break-word" }}>{e.text}</span>
    </div>
  );
}

function Thinking() {
  return (
    <div style={{ display: "flex", alignItems: "center", gap: "10px", color: v("dim"), fontSize: "13.5px", height: "28px" }}>
      <Spark size={15} busy />
      {notice || "Thinking"}
    </div>
  );
}

function TurnView({ turn, live }: { turn: Turn; live: boolean }) {
  const tail = live && running;
  const lastBlock = turn.blocks[turn.blocks.length - 1];
  return (
    <>
      {turn.user && <UserBubble e={turn.user} />}
      {(turn.blocks.length > 0 || tail) && (
        <div className="cd-msg" style={{ display: "flex", gap: "14px" }}>
          <Avatar />
          <div style={{ display: "flex", flexDirection: "column", gap: "12px", minWidth: 0, flex: 1 }}>
            {turn.blocks.map((b, i) =>
              b.t === "say" ? (
                <Focusable key={i} style={{ color: v("body"), lineHeight: 1.55 }}>
                  <Markdown text={b.e.text} accent={v("accent")} />
                </Focusable>
              ) : b.t === "steps" ? (
                <StepsRow key={i} items={b.items} live={tail && b === lastBlock && !streaming} />
              ) : (
                <Note key={i} e={b.e} />
              ),
            )}
            {tail && streaming && (
              <div style={{ color: v("body"), lineHeight: 1.55 }}>
                <Markdown text={streaming} accent={v("accent")} focusable={false} />
                <span className="cd-caret" />
              </div>
            )}
            {tail && !streaming && lastBlock?.t !== "steps" && !asks.length && <Thinking />}
          </div>
        </div>
      )}
    </>
  );
}

// --- composer -------------------------------------------------------------------------------------

function Waveform({ label }: { label: string }) {
  return (
    <div style={{ display: "flex", alignItems: "center", gap: "3px", flex: 1, minWidth: 0 }}>
      {[0, 1, 2, 3, 4].map((i) => (
        <span key={i} className="cd-bar" style={{ animationDelay: `${i * 120}ms` }} />
      ))}
      <span style={{ marginLeft: "10px", color: v("dim"), fontSize: "13.5px", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>{label}</span>
    </div>
  );
}

function Composer({ compact }: { compact?: boolean }) {
  const [input, setInput] = useState("");
  const spokenDraft = useRef(false);
  const addSpoken = (t: string) => {
    spokenDraft.current = true;
    setInput((cur) => (cur.trim() ? `${cur.trim()} ${t}` : t));
  };
  useEffect(() => {
    if (compact) return;
    chatDraft = addSpoken;
    return () => {
      if (chatDraft === addSpoken) chatDraft = null;
    };
  }, []);
  const go = () => {
    const t = input;
    setInput("");
    submit(t, spokenDraft.current);
    spokenDraft.current = false;
  };
  const canSend = !!(input.trim() || shot);
  const listening = mic !== "off";
  return (
    <Focusable
      flow-children="horizontal"
      style={{
        display: "flex",
        boxSizing: "border-box",
        alignItems: "center",
        gap: "4px",
        height: compact ? "48px" : "56px",
        padding: compact ? "0 4px 0 12px" : "0 8px 0 16px",
        borderRadius: v("r"),
        background: v("surface"),
        border: `1px solid ${listening ? `color-mix(in srgb, ${v("accent")} 55%, transparent)` : v("line")}`,
        transition: "border-color .2s",
        width: "100%",
      }}
    >
      {listening ? (
        <Waveform label={mic === "busy" ? "Transcribing…" : autoSend ? "Listening… I'll send it with the screenshot" : "Listening…"} />
      ) : (
        <div className="cd-field" style={{ flex: 1, minWidth: 0 }}>
          <TextField
            value={input}
            focusOnMount={!compact}
            {...({ placeholder: running ? "Reply (sent when Claude finishes)" : compact ? "Ask Claude" : "Message Claude" } as object)}
            onChange={(e) => {
              setInput(e.target.value);
              if (!e.target.value) spokenDraft.current = false;
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter") go();
            }}
          />
        </div>
      )}
      {!listening && !compact && (
        <DialogButton className="cd-btn" style={iconBtn} onClick={() => captureScreen()} aria-label="Attach screenshot">
          <Icon name="capture" size={19} />
        </DialogButton>
      )}
      {hasVoice && (
        <DialogButton
          className="cd-btn"
          style={{ ...iconBtn, color: listening ? v("on-accent") : v("dim"), background: listening ? v("accent") : "transparent" }}
          onClick={() => toggleMic(compact ? undefined : addSpoken)}
          aria-label={listening ? "Done talking" : "Voice input"}
        >
          <Icon name={listening ? "check" : "mic"} size={19} />
        </DialogButton>
      )}
      {!listening && (
        <DialogButton
          className="cd-btn"
          style={{ ...iconBtn, background: canSend || running ? v("text") : v("surface2"), color: canSend || running ? v("bg") : v("faint") }}
          onClick={() => (canSend ? go() : running && stop())}
          aria-label={canSend || !running ? "Send" : "Stop"}
        >
          {canSend || !running ? (
            <Icon name="send" size={18} stroke={2.2} />
          ) : (
            <svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor">
              <rect x="4" y="4" width="16" height="16" rx="3" />
            </svg>
          )}
        </DialogButton>
      )}
    </Focusable>
  );
}

function ShotChip() {
  if (!shot) return null;
  return (
    <Focusable flow-children="horizontal" className="cd-fade" style={{ display: "flex", alignItems: "center", gap: "10px", fontSize: "13px", color: v("dim"), margin: "0 0 8px" }}>
      <span style={{ color: v("accent") }}>
        <Icon name="capture" size={16} />
      </span>
      <span style={{ flex: 1 }}>Screenshot attached. Ask about it, or just send.</span>
      <DialogButton
        className="cd-btn"
        style={{ ...iconBtn, width: "32px", height: "32px" }}
        onClick={() => {
          shot = null;
          notify();
        }}
        aria-label="Remove screenshot"
      >
        <Icon name="x" size={15} />
      </DialogButton>
    </Focusable>
  );
}

// --- full-screen chat page ---------------------------------------------------------------------

function ChatPage() {
  useStore();
  const scroller = useRef<HTMLDivElement>(null);
  const turns = toTurns(history);
  const toBottom = () => scroller.current?.scrollTo({ top: scroller.current.scrollHeight, behavior: "smooth" });
  useLayoutEffect(() => {
    const el = scroller.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [history.length, streaming, running, asks.length, pendingSignIns().length]);

  const app = Router.MainRunningApp;
  const status = asks.length ? "Waiting for you" : running ? "Working" : speaking ? "Speaking" : mic === "rec" ? "Listening" : "Ready";

  return (
    <Root style={{ marginTop: "40px", height: "calc(100% - 40px)", background: v("bg") }}>
      <Focusable
        style={{ height: "100%", display: "flex", flexDirection: "column" }}
        onSecondaryButton={hasVoice ? () => toggleMic(chatDraft ?? undefined) : undefined}
        onSecondaryActionDescription={hasVoice ? (mic === "off" ? "Talk" : "Done talking") : undefined}
        onOptionsButton={toBottom}
        onOptionsActionDescription="Latest"
      >
        <Focusable
          flow-children="horizontal"
          style={{ height: "64px", flexShrink: 0, padding: "0 28px", display: "flex", alignItems: "center", gap: "10px", borderBottom: `1px solid ${v("line")}` }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: "12px", flex: 1, minWidth: 0 }}>
            <div style={{ width: "34px", height: "34px", borderRadius: v("r-sm"), background: v("surface"), display: "flex", alignItems: "center", justifyContent: "center" }}>
              <Spark size={20} busy={running} />
            </div>
            <div style={{ minWidth: 0 }}>
              <div style={{ fontFamily: v("display"), fontSize: "20px", fontWeight: 500, lineHeight: 1.1 }}>Claude</div>
              <div style={{ fontSize: "12px", color: asks.length ? v("accent") : v("dim"), whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>
                {status}
                {chatGame ? ` · ${chatGame} chat` : app ? ` · ${app.display_name}` : ""}
              </div>
            </div>
          </div>
          {speaking && (
            <DialogButton className="cd-btn cd-fade" style={{ ...pill, color: v("accent") }} onClick={() => stopSpeaking()}>
              <Icon name="volume" size={16} />
              Stop voice
            </DialogButton>
          )}
          <DialogButton className="cd-btn" style={pill} onClick={menu("Model", MODELS, model, chooseModel)}>
            <Icon name="chip" size={16} />
            {modelInfo(model).label}
            <Icon name="chevronDown" size={14} color={v("faint")} />
          </DialogButton>
          <DialogButton className="cd-btn" style={pill} onClick={menu("Mode", MODES, mode, chooseMode)}>
            <Icon name={modeInfo(mode).icon} size={16} />
            {modeInfo(mode).label}
            <Icon name="chevronDown" size={14} color={v("faint")} />
          </DialogButton>
          <div style={{ padding: "0 6px" }}>
            <UsageRing w={usage?.unifiedWindows?.five_hour} />
          </div>
          <DialogButton className="cd-btn" style={{ ...iconBtn, color: remoteUrl ? v("accent") : v("dim") }} onClick={continueOnPhone} aria-label="Continue on phone">
            <Icon name="phone" size={20} />
          </DialogButton>
          <DialogButton className="cd-btn" style={iconBtn} onClick={showChats} aria-label="Chats">
            <Icon name="plan" size={20} />
          </DialogButton>
          <DialogButton className="cd-btn" style={iconBtn} onClick={startOver} aria-label="New chat">
            <Icon name="pencil" size={20} />
          </DialogButton>
        </Focusable>

        <div ref={scroller} style={{ flex: 1, overflowY: "auto", display: "flex", justifyContent: "center" }}>
          <div style={{ width: "780px", maxWidth: "calc(100% - 48px)", padding: "28px 0 16px", display: "flex", flexDirection: "column", gap: "18px" }}>
            <SignInBanner />
            {turns.length === 0 && !running && (
              <div className="cd-fade" style={{ textAlign: "center", marginTop: "64px", display: "flex", flexDirection: "column", alignItems: "center", gap: "10px" }}>
                <Spark size={40} />
                <div style={{ fontFamily: v("display"), fontSize: "30px", fontWeight: 400, margin: "6px 0 2px" }}>What are we playing today?</div>
                <div style={{ color: v("dim"), fontSize: "14px", marginBottom: "18px" }}>Ask anything, or let Claude look at your screen.</div>
                <Focusable flow-children="horizontal" style={{ display: "flex", gap: "10px", justifyContent: "center", flexWrap: "wrap" }}>
                  {PRESETS.map((p) => (
                    <DialogButton key={p.text} className="cd-btn" style={{ ...pill, height: "42px", padding: "0 16px" }} onClick={() => submit(p.text)}>
                      <span style={{ color: v("accent") }}>
                        <Icon name={p.icon} size={16} />
                      </span>
                      {p.text}
                    </DialogButton>
                  ))}
                </Focusable>
              </div>
            )}
            {turns.map((t, i) => (
              <TurnView key={t.user?.ts ?? `t${i}`} turn={t} live={i === turns.length - 1} />
            ))}
            {pendingSignIns().map((r) => (
              <SignInCard key={r.id} req={r} notify={notify} />
            ))}
            {asks.map((a) => (
              <div key={a.id} style={{ paddingLeft: "42px" }}>
                <AskCard ask={a} answer={answer} />
              </div>
            ))}
          </div>
        </div>

        <div style={{ flexShrink: 0, display: "flex", justifyContent: "center", padding: "8px 0 56px" }}>
          <div style={{ width: "780px", maxWidth: "calc(100% - 48px)" }}>
            <ShotChip />
            <Composer />
          </div>
        </div>
      </Focusable>
    </Root>
  );
}

// --- hold-to-talk caption over games ------------------------------------------------------------

type PttPhase = "idle" | "ready" | "listening" | "dictating" | "typed" | "transcribing" | "thinking" | "answer" | "error";
let ptt: PttPhase = "idle";
let pttQuestion = "";
let pttError = "";
let pttFrom = 0; // history length when the question was sent; the answer is what comes after
let pttHide: ReturnType<typeof setTimeout> | null = null;

function pttSet(phase: PttPhase, hideAfterMs?: number) {
  if ((phase === "idle") !== (ptt === "idle")) captionState(phase !== "idle").catch(() => {});
  ptt = phase;
  if (pttHide) clearTimeout(pttHide);
  pttHide = hideAfterMs ? setTimeout(() => pttSet("idle"), hideAfterMs) : null;
  notify();
}

let pttRole: "ask" | "dictate" = "ask";
/** Over a game, when Steam's over-game hook isn't there the mic badge can't show, so a short
 *  notification with the mic says it instead. */
function micToast(role: "ask" | "dictate") {
  if (!Router.MainRunningApp || compositionHook()) return;
  toaster.toast({ title: role === "dictate" ? "Dictating" : "Listening", body: "Let go of the buttons to send.",
    icon: <Icon name="mic" size={20} stroke={2.4} color={themeById(theme).accent} />, duration: 2500 } as any);
}

function onPtt(ev: { phase: string; text?: string; shot?: string | null; role?: string }) {
  if (ev.phase === "ready") {
    pttRole = ev.role === "dictate" ? "dictate" : "ask";
    pttQuestion = "";
    pttSet("ready", 4000);
  } else if (ev.phase === "listening") {
    pttQuestion = "";
    pttRole = "ask";
    pttSet("listening");
    micToast("ask");
  } else if (ev.phase === "dictating") {
    pttQuestion = "";
    pttRole = "dictate";
    pttSet("dictating");
    micToast("dictate");
  } else if (ev.phase === "dictated" && ev.text) {
    pttQuestion = ev.text;
    const ok = typeText(ev.text);
    if (!ok) pttError = "Couldn't type here. Open a text box first.";
    pttSet(ok ? "typed" : "error", ok ? 1800 : 3500);
  } else if (ev.phase === "transcribing") pttSet("transcribing");
  else if (ev.phase === "idle" || ev.phase === "dismiss") pttSet("idle");
  else if (ev.phase === "error") {
    pttError = ev.text || "Something went wrong";
    pttSet("error", 4000);
    if (captionMaybeHidden()) toaster.toast({ title: "Claude", body: pttError });
  } else if (ev.phase === "heard" && ev.text) {
    pttQuestion = ev.text;
    pttFrom = history.length;
    pttToasted = false;
    pttSet("thinking");
    if (captionMaybeHidden()) toaster.toast({ title: "Claude is thinking", body: `“${ev.text.slice(0, 120)}”`, duration: 2500 } as any);
    const inGame = !!Router.MainRunningApp;
    send(ev.text, deckContext(), inGame ? ev.shot ?? null : null, true);
  }
}

/** The reply to the hold-to-talk question so far. */
function pttAnswer(): string {
  const said = history
    .slice(pttFrom)
    .filter((e) => e.kind === "assistant")
    .map((e) => e.text)
    .join("\n\n");
  return running && streaming ? `${said ? said + "\n\n" : ""}${streaming}` : said;
}

// Keep the caption in step with the conversation: show the answer, then fade once it's been
// read (or spoken).
function pttTick() {
  if (ptt === "thinking" && (streaming || pttAnswer())) pttSet("answer");
  if ((ptt === "thinking" || ptt === "answer") && !running && history.length > pttFrom + 1) {
    if (!pttToasted && captionMaybeHidden()) {
      // The answer as a Steam notification too: Steam draws those over the game on every handheld.
      pttToasted = true;
      const text = pttAnswer() || history.slice(pttFrom).find((e) => e.kind === "error")?.text || "";
      if (text)
        toaster.toast({
          title: "Claude",
          body: text.length > 220 ? text.slice(0, 220).replace(/\s+\S*$/, "") + "…" : text,
          icon: <Icon name="spark" size={20} stroke={2.4} color={themeById(theme).accent} />,
          duration: Math.min(15000, Math.max(6000, text.split(/\s+/).length * 300)),
          onClick: openChatFromToast,
        } as any);
    }
    if (ptt === "thinking") ptt = "answer";
    if (speaking) {
      if (pttHide) clearTimeout(pttHide);
      pttHide = null;
    } else if (!pttHide) {
      const words = pttAnswer().split(/\s+/).length;
      pttSet("answer", Math.min(20000, Math.max(6000, words * 330)));
    }
  }
}

/** Steam's store behind the over-game hook (v1.0.21): on the Legion the hook itself isn't found, so
 *  the pop-up drew without taking input. The store object with Add/Remove...CompositionStateRequest
 *  is found instead and asked directly, the way the hook does. */
let compStore: any | null | undefined;
function compositionStore() {
  if (compStore === undefined) {
    try {
      compStore =
        findModuleExport((e: any) => e && typeof e === "object" && typeof e.AddMinimumCompositionStateRequest === "function" && typeof e.RemoveMinimumCompositionStateRequest === "function") ?? null;
    } catch {
      compStore = null;
    }
  }
  return compStore;
}

let compDiagDone = false;
function compositionDiag() {
  if (compDiagDone) return;
  compDiagDone = true;
  const st = compositionStore();
  const src = (f: any) => (typeof f === "function" ? f.toString().replace(/\s+/g, " ").slice(0, 160) : "none");
  logUi(`over-game hook ${compositionHook() ? "found" : "not found"}; store ${st ? "found" : "not found"}` + (st ? `; Add: ${src(st.AddMinimumCompositionStateRequest)}; Change: ${src(st.ChangeMinimumCompositionStateRequest)}` : ""));
}

/** Asks the store for a composition state while mounted; returns how it went, for the log. */
function useStoreComposition(state: number, on: boolean, tag: string) {
  useEffect(() => {
    if (!on || compositionHook()) return;
    const st = compositionStore();
    if (!st) {
      logUi(`${tag}: no over-game hook or store, the pop-up can't take input from the game`);
      return;
    }
    let handle: any;
    try {
      handle = st.AddMinimumCompositionStateRequest(state);
      logUi(`${tag}: over-game input via Steam's store (handle ${typeof handle})`);
    } catch (e) {
      logUi(`${tag}: store request failed: ${e}`);
      return;
    }
    return () => {
      try {
        st.RemoveMinimumCompositionStateRequest(handle);
      } catch (e) {
        logUi(`${tag}: store release failed: ${e}`);
      }
    };
  }, [on, state]);
}

let useComposition: ((state: number, name: string) => void) | null | undefined;
function compositionHook() {
  if (useComposition === undefined) {
    // Steam's hook that keeps its window composited over the running game. Newer Steam clients
    // may word it differently, so try the original match, then a broader one.
    const find = (re: RegExp) => {
      try {
        return (
          findModuleExport((e: any) => {
            if (typeof e !== "function") return false;
            const src = e.toString();
            return re.test(src) && !src.startsWith("class") && src.length < 2000;
          }) ?? null
        );
      } catch {
        return null;
      }
    };
    useComposition = find(/AddMinimumCompositionStateRequest/) ?? find(/MinimumCompositionState/);
    console.log(`[Claude] over-game caption hook ${useComposition ? "found" : "not found"}`);
  }
  return useComposition;
}

/** True when the caption might not be seen over the game, so the answer also goes out as a
 *  Steam notification: the user picked that, or Steam's over-game hook wasn't found. */
function captionMaybeHidden() {
  const inGame = !!Router.MainRunningApp;
  if (popup === "toast") return true;
  if (popup === "both") return inGame;
  return inGame && !compositionHook();
}

/** Asks Steam to draw its window over the running game (like a notification), without taking input. */
function OverGame() {
  const hook = compositionHook();
  hook?.(1 /* Notification */, "ClaudeCaption");
  return null;
}

/** Hold to ask: a mic pinned to the bottom-right corner, over the game. Grey ring: the buttons are
 *  down and the mic is starting (waiting for you). Filled and pulsing: listening. Dim: got it,
 *  sending. */
function MicBadge() {
  const state = ptt === "ready" ? "waiting" : ptt === "listening" || ptt === "dictating" ? "listening" : ptt === "transcribing" ? "sending" : null;
  if (!state) return null;
  const on = state === "listening";
  return (
    <Root style={{ position: "fixed", right: "22px", bottom: "22px", zIndex: 99999, pointerEvents: "none" }}>
      <OverGame />
      <div className="cd-fade" style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: "4px" }}>
        <div
          style={{
            width: "54px", height: "54px", borderRadius: "27px", boxSizing: "border-box",
            display: "flex", alignItems: "center", justifyContent: "center",
            background: on ? v("accent") : `color-mix(in srgb, ${v("bg")} 85%, transparent)`,
            border: `2px solid ${state === "waiting" ? v("dim") : v("accent")}`,
            color: on ? v("on-accent") : state === "waiting" ? v("dim") : v("accent"),
            boxShadow: "0 6px 20px rgba(0,0,0,.5)",
            animation: on ? "cdRing 1.1s ease-out infinite" : state === "sending" ? "cdCaret 1s steps(1) infinite" : undefined,
            opacity: state === "sending" ? 0.85 : 1,
          }}
        >
          <Icon name="mic" size={26} stroke={2.2} />
        </div>
        <div style={{ fontSize: "11px", fontWeight: 600, color: "#fff", textShadow: "0 1px 3px rgba(0,0,0,.9)" }}>
          {state === "waiting" ? "Ready" : state === "sending" ? "Sending" : pttRole === "dictate" ? "Dictating" : "Listening"}
        </div>
      </div>
    </Root>
  );
}

function Caption() {
  useStore(false);
  useEffect(pttTick);
  if (ptt === "idle") return null;
  // While the buttons are held, only the mic badge shows (no text bar), as asked for on the Legion Go S.
  if (ptt === "ready" || ptt === "listening" || ptt === "dictating") return <MicBadge />;
  // "Notification only": keep just the Listening/Dictating bar, the answer goes out as a toast.
  if (popup === "toast") return ptt === "transcribing" ? <MicBadge /> : null;
  const answer = ptt === "answer" ? pttAnswer() : "";
  const short = answer.length > 360 ? answer.slice(0, 360).replace(/\s+\S*$/, "") + "…" : answer;
  const needsYou = asks.length > 0 && (ptt === "thinking" || ptt === "answer");
  return (
    <>
    {ptt === "transcribing" && <MicBadge />}
    <Root
      style={{
        position: "fixed",
        top: "18px",
        left: "50%",
        transform: "translateX(-50%)",
        width: "min(720px, calc(100vw - 48px))",
        zIndex: 99999,
        pointerEvents: "none",
      }}
    >
      <OverGame />
      <div
        className="cd-card"
        style={{
          boxSizing: "border-box",
          background: `color-mix(in srgb, ${v("bg")} 90%, transparent)`,
          backdropFilter: "blur(12px)",
          border: `1px solid ${v("line")}`,
          borderRadius: v("r"),
          padding: "14px 18px",
          boxShadow: "0 12px 40px rgba(0,0,0,.45)",
          display: "flex",
          gap: "14px",
          alignItems: "flex-start",
        }}
      >
        <div style={{ marginTop: "2px" }}>
          <Spark size={20} busy={ptt === "transcribing" || ptt === "thinking" || (ptt === "answer" && running)} />
        </div>
        <div style={{ flex: 1, minWidth: 0, display: "flex", flexDirection: "column", gap: "6px" }}>
          {ptt === "typed" && (
            <div style={{ color: v("body"), fontSize: "15px", display: "flex", gap: "8px", alignItems: "center" }}>
              <Icon name="check" size={16} color={v("ok")} />
              Typed “{pttQuestion}”
            </div>
          )}
          {ptt === "transcribing" && <div style={{ color: v("dim"), fontSize: "15px" }}>Got it…</div>}
          {ptt === "error" && <div style={{ color: v("warn"), fontSize: "15px" }}>{pttError}</div>}
          {pttQuestion && (ptt === "transcribing" || ptt === "thinking" || ptt === "answer") && (
            <div style={{ color: v("dim"), fontSize: "13px", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>“{pttQuestion}”</div>
          )}
          {ptt === "thinking" && !needsYou && <div style={{ color: v("body"), fontSize: "15px" }}>{notice || "Thinking"}</div>}
          {needsYou && (
            <div style={{ color: v("accent"), fontSize: "15px", display: "flex", alignItems: "center", gap: "8px" }}>
              <Icon name="shield" size={16} />
              Claude needs your OK. Open the Claude menu to answer.
            </div>
          )}
          {short && (
            <div style={{ color: v("text"), fontSize: "16px", lineHeight: 1.45 }}>
              <Markdown text={short} accent={v("accent")} focusable={false} />
            </div>
          )}
        </div>
        {speaking && ptt === "answer" && (
          <span style={{ color: v("accent"), marginTop: "2px" }}>
            <Icon name="volume" size={18} />
          </span>
        )}
      </div>
      {(ptt === "answer" || ptt === "thinking" || ptt === "error") && (
        <div className="cd-fade" style={{ textAlign: "right", fontSize: "11px", color: v("faint"), marginTop: "6px", paddingRight: "6px", textShadow: "0 1px 3px rgba(0,0,0,.8)" }}>
          Press {pttLabel} to dismiss
        </div>
      )}
    </Root>
    </>
  );
}

// --- Steam integration: game pages, game sessions, screenshots ---------------------------------

const GAME_PROMPTS: { icon: IconName; label: string; prompt: (name: string) => string }[] = [
  { icon: "gauge", label: "Make it run better", prompt: (n) => `Make ${n} run as well as it can on this ${deviceName}: performance settings, Proton version and launch options. Check what's known about it first.` },
  { icon: "alert", label: "Fix a problem", prompt: (n) => `${n} isn't working right. Ask me what's happening, then find out why and fix it.` },
  { icon: "layers", label: "Mods and tweaks", prompt: (n) => `What are the best mods or tweaks for ${n} on the ${deviceName}? Offer to set them up.` },
  { icon: "question", label: "Is it worth playing?", prompt: (n) => `Should I play ${n}? Tell me what it's like, how long it is and how it runs on the ${deviceName}, in a few sentences.` },
];

function askAboutGame(appid: number, name: string, prompt: string) {
  openChat();
  setTimeout(() => submit(prompt.replace(name, `${name} (appid ${appid})`)), 300);
}

function AskOnGamePage({ overview }: { overview: any }) {
  // Not a view of Claude: the game's library page stays mounted behind a running game, and counting
  // it kept every approval pop-up and toast from showing while playing (v1.0.21).
  useStore(false);
  const name = overview?.display_name ?? "this game";
  const appid = overview?.appid;
  const open = (e: any) =>
    showContextMenu(
      <Menu label={`Ask Claude about ${name}`}>
        {GAME_PROMPTS.map((p) => (
          <MenuItem key={p.label} onSelected={() => askAboutGame(appid, name, p.prompt(name))}>
            {p.label}
          </MenuItem>
        ))}
        <MenuItem onSelected={() => askAboutGame(appid, name, `About ${name}: `.trim())}>Something else…</MenuItem>
      </Menu>,
      e?.currentTarget ?? window,
    );
  return (
    <Root style={{ position: "absolute", top: "56px", right: "24px", zIndex: 7 }}>
      <DialogButton
        className="cd-btn"
        style={{ ...pill, height: "38px", padding: "0 14px", background: `color-mix(in srgb, ${v("bg")} 80%, transparent)`, backdropFilter: "blur(8px)" }}
        onClick={open}
      >
        <Spark size={16} />
        Ask Claude
      </DialogButton>
    </Root>
  );
}

function patchGamePage() {
  return routerHook.addPatch("/library/app/:appid", (tree: any) => {
    const routeProps = findInReactTree(tree, (x: any) => x?.renderFunc);
    if (routeProps) {
      let overview: any;
      const handler = createReactTreePatcher(
        [
          (t: any) => {
            const node = findInReactTree(t, (x: any) => x?.props?.children?.props?.overview);
            overview = node?.props?.children?.props?.overview;
            return node?.props?.children;
          },
        ],
        (_: any, ret: any) => {
          const container = findInReactTree(
            ret,
            (x: any) => Array.isArray(x?.props?.children) && x?.props?.className?.includes(appDetailsClasses.InnerContainer),
          );
          if (container && !container.props.children.some((c: any) => c?.key === "claude-ask")) {
            container.props.children.splice(1, 0, <AskOnGamePage key="claude-ask" overview={overview} />);
          }
          return ret;
        },
        "ClaudeGamePage",
      );
      afterPatch(routeProps, "renderFunc", handler);
    }
    return tree;
  });
}

const started = new Map<number, number>(); // appid -> launch time

function appName(appid: number) {
  try {
    return (window as any).appStore?.GetAppOverviewByAppID(appid)?.display_name ?? `app ${appid}`;
  } catch {
    return `app ${appid}`;
  }
}

/** Offer help when a game quits right after launching (usually a crash). Nothing is sent unless tapped. */
function onLifetime(n: { unAppID: number; bRunning: boolean }) {
  if (!n?.unAppID) return;
  if (n.bRunning) {
    started.set(n.unAppID, Date.now());
    return;
  }
  const t0 = started.get(n.unAppID);
  started.delete(n.unAppID);
  if (!t0) return;
  const secs = Math.round((Date.now() - t0) / 1000);
  if (secs > 90) return;
  const name = appName(n.unAppID);
  toaster.toast({
    title: `${name} closed after ${secs}s`,
    body: "Tap and Claude will find out why.",
    icon: <Icon name="alert" size={20} color={themeById(theme).accent} />,
    duration: 8000,
    onClick: () => {
      openChatFromToast();
      setTimeout(
        () => submit(`${name} (appid ${n.unAppID}) closed ${secs} seconds after I launched it. Find out why and fix it if you can.`),
        600,
      );
    },
  });
}

/** After a Steam screenshot (Steam + R1 on a Deck, Legion + R1 on a Legion Go S), offer to ask about it. */
async function onScreenshot() {
  try {
    const s = await SteamClient.Screenshots.GetLastScreenshotTaken();
    if (!s?.hHandle) return;
    // Steam expects the app id as a string here, whatever its type declarations say.
    const path: string = await (SteamClient.Screenshots as any).GetLocalScreenshotPath(String(s.nAppID), s.hHandle);
    if (!path) return;
    toaster.toast({
      title: "Screenshot saved",
      body: "Tap to ask Claude about it.",
      icon: <Icon name="capture" size={20} color={themeById(theme).accent} />,
      duration: 6000,
      onClick: () => {
        shot = path;
        notify();
        openChatFromToast();
      },
    });
  } catch (e) {
    console.warn("Claude: screenshot hook failed", e);
  }
}

// Low-battery offer (v1.0.16): once per drop below 20%, armed again after charging or going back
// above 25%. On the Legion Go S, Steam sends battery updates in bursts, and in v1.0.15 each one got
// past the check while the battery state was still being read, so the notice kept coming back.
let batteryLow = false; // offered for this drop already (or checking right now)

async function onBattery(b: { flLevel?: number; nSecondsRemaining?: number; eACState?: number }) {
  const level = b.flLevel ?? 1;
  if (level >= 0.25) {
    batteryLow = false;
    return;
  }
  const app = Router.MainRunningApp;
  if (!app || level > 0.2 || batteryLow) return;
  batteryLow = true; // before any await, so a burst of updates can't each show the notice
  const state = (await batteryStatus().catch(() => null)) ?? "";
  // Only when it's running on battery. If the battery's status can't be read, trust Steam's warning.
  if (state && !/discharging/i.test(state)) {
    batteryLow = false; // plugged in: offer again if it drops on battery later
    return;
  }
  const pct = Math.round(level * 100);
  const mins = b.nSecondsRemaining && b.nSecondsRemaining > 0 ? Math.round(b.nSecondsRemaining / 60) : null;
  const game = app.display_name;
  const appid = app.appid;
  let asked = false;
  toaster.toast({
    title: `Battery ${pct}%${mins ? ` · about ${mins} min left` : ""}`,
    body: "Tap and Claude will stretch it for this game.",
    icon: <Icon name="gauge" size={20} color={themeById(theme).accent} />,
    duration: 8000,
    onClick: () => {
      if (asked) return; // one request per notice, however many taps
      asked = true;
      // Send right away: over a game the chat may not open, and the answer and any approval
      // (which always asks first) pop up over the game.
      submit(
        `My battery is at ${pct}%${mins ? ` with about ${mins} minutes left` : ""} while playing ${game} (appid ${appid}). Stretch it: lower the FPS cap, refresh rate or TDP sensibly for this game, then tell me in one line what you changed and roughly how much longer it should last.`,
      );
      if (!Router.MainRunningApp) openChatFromToast();
    },
  });
}

function registerSteamHooks(): () => void {
  const subs: { unregister?: () => void }[] = [];
  // Each hook on its own, so one missing on this Steam build (they differ between handhelds and
  // Steam versions) doesn't take the others down with it.
  const hook = (what: string, f: () => { unregister?: () => void } | undefined) => {
    try {
      const h = f();
      if (h) subs.push(h);
    } catch (e) {
      console.warn(`Claude: Steam hook ${what} unavailable`, e);
    }
  };
  hook("battery", () => SteamClient.System.RegisterForBatteryStateChanges(onBattery));
  hook("app lifetime", () => SteamClient.GameSessions.RegisterForAppLifetimeNotifications(onLifetime));
  hook("screenshots", () => SteamClient.GameSessions.RegisterForScreenshotNotification(() => setTimeout(onScreenshot, 800)));
  const page = patchGamePage();
  return () => {
    subs.forEach((s) => s?.unregister?.());
    routerHook.removePatch("/library/app/:appid", page);
  };
}

/** Dictation: type the transcript into whatever text box has focus, through Steam's keyboard. */
function typeText(text: string) {
  try {
    SteamClient.Input.ControllerKeyboardSendText(text);
    return true;
  } catch (e) {
    console.warn("Claude: typing failed", e);
    return false;
  }
}

// --- Quick Access panel ---------------------------------------------------------------------------

const VOICES: { id: Voice; label: string; desc: string }[] = [
  { id: "voice", label: "When I talk", desc: "Claude answers out loud when you asked by voice." },
  { id: "always", label: "Always", desc: "Every reply is read aloud." },
  { id: "off", label: "Off", desc: "Replies stay on screen only." },
];

/** A padded block inside the Quick Access panel. Decky's rows add their own odd margins, so the
 *  custom parts of the panel use one container with a consistent rhythm instead. */
function Stack({ gap = 12, children, style }: { gap?: number; children: any; style?: CSSProperties }) {
  return <div style={{ display: "flex", flexDirection: "column", gap: `${gap}px`, width: "100%", boxSizing: "border-box", ...style }}>{children}</div>;
}

/** Steam Deck defaults; the backend sends the list for the handheld it's on (Legion Go S: Y1/Y2). */
let CHORD_PRESETS: { id: string; label: string }[] = [
  { id: "l4r4", label: "L4 + R4" },
  { id: "l5r5", label: "L5 + R5" },
  { id: "l4l5", label: "L4 + L5 (left side)" },
  { id: "r4r5", label: "R4 + R5 (right side)" },
  { id: "l4", label: "L4" },
  { id: "r4", label: "R4" },
  { id: "l5", label: "L5" },
  { id: "r5", label: "R5" },
  { id: "viewmenu", label: "View + Menu" },
  { id: "l3r3", label: "Both stick clicks" },
  { id: "pads", label: "Both trackpad clicks" },
  { id: "off", label: "Off" },
];
/** Presets that use buttons games also see (the back buttons are unbound in most games). */
let SHARED_WITH_GAMES = new Set(["viewmenu", "l3r3", "pads"]);

/** Ask the user to hold the buttons they want, and bind them. */
async function recordChord(role: "ask" | "dictate") {
  const modal = showModal(
    <ModalRoot bAllowFullSize={false} onCancel={() => modal.Close()}>
      <div className="cd-root" style={{ ...(themeVars(themeById(theme)) as CSSProperties), display: "flex", gap: "18px", alignItems: "center" }}>
        <span style={{ color: v("accent") }}>
          <Icon name="gamepad" size={40} />
        </span>
        <div>
          <div style={{ fontFamily: v("display"), fontSize: "22px", marginBottom: "6px" }}>Hold your new shortcut</div>
          <div style={{ color: v("dim"), fontSize: "14px", lineHeight: 1.5 }}>
            Press and hold the buttons you want for {role === "ask" ? "asking Claude" : "dictation"} for a second, then let go. Back
            buttons work best: they don't do anything in most games.
          </div>
        </div>
      </div>
    </ModalRoot>,
  );
  const r = await captureChord(role).catch((e) => ({ error: String(e) }) as { error: string; spec?: string; label?: string });
  modal.Close();
  if (r.spec) {
    if (role === "ask") {
      pttChord = r.spec;
      pttLabel = r.label ?? r.spec;
    } else {
      dictateChord = r.spec;
      dictateLabel = r.label ?? r.spec;
    }
    toaster.toast({ title: "Shortcut saved", body: `${role === "ask" ? "Ask Claude" : "Dictate"}: hold ${r.label}` });
  } else toaster.toast({ title: "Shortcut not changed", body: r.error ?? "Try again." });
  notify();
}

const setPopupCall = callable<[popup: string], boolean>("set_popup");
const micInUse = callable<[], { mic: string; label: string }>("mic_in_use");
const setMicCall = callable<[mic: string], boolean>("set_mic");

/** Microphone: the Bluetooth headset's mic when one is connected, else the built-in one. */
function MicSetting() {
  const [m, setM] = useState<{ mic: string; label: string } | null>(null);
  useEffect(() => {
    let alive = true;
    const load = () => micInUse().then((r) => alive && setM(r)).catch(() => {});
    load();
    const t = setInterval(load, 5000); // headphones connect and disconnect while the panel is open
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, []);
  return (
    <DropdownItem
      label="Microphone"
      description={`Mic in use: ${m?.label ?? "checking…"}`}
      rgOptions={[
        { data: "auto", label: "Headset mic when connected" },
        { data: "builtin", label: "Built-in mic only" },
      ]}
      selectedOption={m?.mic ?? "auto"}
      onChange={(o) => {
        setM({ mic: o.data, label: "checking…" });
        setMicCall(o.data).then(() => micInUse().then(setM)).catch(() => {});
      }}
    />
  );
}

const controllerInput = callable<[], ControllerDebug>("controller_input");
interface ControllerDebug {
  device: string;
  controller: string | null;
  path: string | null;
  error: string | null;
  reports: number;
  raw: string;
  pressed: string;
  words: string;
}

/** Shows what the plugin reads from the controller, live, so a button map can be checked. */
function ControllerInput() {
  const [open, setOpen] = useState(false);
  const [d, setD] = useState<ControllerDebug | null>(null);
  useEffect(() => {
    if (!open) return;
    let alive = true;
    const poll = () => controllerInput().then((r) => alive && setD(r)).catch(() => {});
    poll();
    const t = setInterval(poll, 250);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, [open]);
  const mono = { fontFamily: "monospace", fontSize: "11px", color: v("dim"), wordBreak: "break-all" } as CSSProperties;
  return (
    <Focusable style={{ display: "flex", flexDirection: "column", gap: "6px", width: "100%" }}>
      <DialogButton className="cd-btn" style={{ ...ghostBtn, width: "100%", boxSizing: "border-box", padding: "0 14px" }} onClick={() => setOpen(!open)}>
        <Icon name="gamepad" size={16} />
        <span style={{ flex: 1, textAlign: "left" }}>{open ? "Hide controller input" : "Show controller input"}</span>
      </DialogButton>
      {open && (
        <div style={{ display: "flex", flexDirection: "column", gap: "4px", padding: "8px 10px", borderRadius: v("r"), background: v("sunken"), fontSize: "12.5px" }}>
          {!d && <div style={{ color: v("dim") }}>Reading…</div>}
          {d && (
            <>
              <div>
                {d.device} · {d.controller
                  ? `reading ${({ steam_deck: "the Steam Deck controller", virtual_deck: "SteamOS's virtual controller", legion_go_s: "the Legion Go S controller" } as any)[d.controller] ?? d.controller}`
                  : "no controller found"}
              </div>
              <div>Held now: {d.pressed || "nothing"}</div>
              <div>Caption over games: {compositionHook() ? "Steam hook found" : "Steam hook not found"}</div>
              {d.error && <div style={{ color: v("warn") }}>{d.error}</div>}
              <div style={mono}>
                {d.path ?? "-"} · {d.reports} reports · {d.words}
              </div>
              <div style={mono}>{d.raw || "no report yet"}</div>
              <div style={{ color: v("faint"), fontSize: "11.5px" }}>Press buttons and check the names. If one is wrong, a photo of this box helps fix it.</div>
            </>
          )}
        </div>
      )}
    </Focusable>
  );
}

function ChordSetting({ role }: { role: "ask" | "dictate" }) {
  const cur = role === "ask" ? pttChord : dictateChord;
  const other = role === "ask" ? dictateChord : pttChord;
  const curLabel = role === "ask" ? pttLabel : dictateLabel;
  const options = CHORD_PRESETS.filter((p) => p.id === "off" || p.id !== other).map((p) => ({ data: p.id, label: p.label }));
  if (!CHORD_PRESETS.some((p) => p.id === cur)) options.unshift({ data: cur, label: `${curLabel} (custom)` });
  options.push({ data: "__record", label: "Record new combo…" });
  return (
    <DropdownItem
      label={role === "ask" ? "Hold to ask" : "Hold to dictate"}
      description={
        cur === "off"
          ? "Off"
          : (role === "ask"
              ? "Hold anywhere, even in a game, and ask. Press again to dismiss the answer."
              : "Types what you say into the text box you're in.") +
            (SHARED_WITH_GAMES.has(cur) || cur.startsWith("m:") ? " The game sees these presses too." : "")
      }
      rgOptions={options}
      selectedOption={cur}
      onChange={(o) => {
        if (o.data === "__record") return void recordChord(role);
        const label = CHORD_PRESETS.find((p) => p.id === o.data)?.label.replace(/ \(.*\)$/, "") ?? o.data;
        if (role === "ask") {
          pttChord = o.data;
          pttLabel = label;
          setPttCall(o.data);
        } else {
          dictateChord = o.data;
          dictateLabel = label;
          setDictateCall(o.data);
        }
        notify();
      }}
    />
  );
}

/** Background jobs Claude scheduled (transient systemd user units named claude-*). */
function Jobs() {
  const [jobs, setJobs] = useState<Job[]>([]);
  useEffect(() => {
    let alive = true;
    const load = () => listJobs().then((j) => alive && setJobs(j)).catch(() => {});
    load();
    const t = setInterval(load, 15000);
    return () => {
      alive = false;
      clearInterval(t);
    };
  }, []);
  const shown = jobs.filter((j) => j.unit.endsWith(".timer") || j.state === "active");
  if (!shown.length) return null;
  return (
    <PanelSection title="Jobs">
      <Stack gap={8} style={{ paddingBottom: "6px" }}>
        {shown.map((j) => (
          <Focusable key={j.unit} flow-children="horizontal" style={{ display: "flex", alignItems: "center", gap: "10px" }}>
            <span style={{ color: j.state === "active" ? v("accent") : v("dim") }}>
              <Icon name={j.unit.endsWith(".timer") ? "auto" : "terminal"} size={16} />
            </span>
            <div style={{ flex: 1, minWidth: 0 }}>
              <div style={{ fontSize: "13px", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>
                {j.description && !j.description.startsWith("/") ? j.description : j.unit.replace(/^claude-|\.(service|timer)$/g, "")}
              </div>
              <div style={{ fontSize: "11px", color: v("faint") }}>
                {j.unit.endsWith(".timer") ? "Scheduled" : j.sub === "running" ? "Running" : j.sub}
              </div>
            </div>
            <DialogButton
              className="cd-btn"
              style={{ ...iconBtn, width: "32px", height: "32px" }}
              onClick={() => cancelJob(j.unit).then(() => setJobs((cur) => cur.filter((x) => x.unit !== j.unit)))}
            >
              <Icon name="x" size={15} />
            </DialogButton>
          </Focusable>
        ))}
      </Stack>
    </PanelSection>
  );
}

function Panel() {
  useStore();
  // Signed out: only the sign-in card and the settings that work without an account.
  const out = useSignedOut();
  const app = Router.MainRunningApp;
  const turns = toTurns(history);
  const lastTurn = turns[turns.length - 1];
  const said = lastTurn?.blocks.filter((b): b is { t: "say"; e: Entry } => b.t === "say").pop();
  const stepCount = lastTurn?.blocks.reduce((n, b) => n + (b.t === "steps" ? b.items.filter((i) => i.kind === "tool").length : 0), 0) ?? 0;
  const status = asks.length ? "Needs you" : running ? "Working" : speaking ? "Speaking" : mic === "rec" ? "Listening" : "Ready";
  const dot = asks.length || speaking || mic === "rec" ? v("accent") : running ? v("warn") : v("ok");
  const label = { fontSize: "11px", letterSpacing: ".06em", textTransform: "uppercase" as const, color: v("faint"), fontWeight: 600 };
  const wide = { width: "100%", boxSizing: "border-box" as const };

  return (
    <Root>
      {panelAsk && <PanelAsk />}
      <PanelSection>
        <Stack gap={14} style={{ padding: "4px 0 8px" }}>
          <div style={{ display: "flex", alignItems: "center", gap: "10px" }}>
            <Spark size={20} busy={running} />
            <span style={{ fontFamily: v("display"), fontSize: "20px", fontWeight: 500, flex: 1 }}>Claude</span>
            <span style={{ fontSize: "12px", color: v("dim"), display: "flex", alignItems: "center", gap: "6px" }}>
              <span style={{ width: "7px", height: "7px", borderRadius: "4px", background: dot }} />
              {status}
            </span>
          </div>

          <SetupCard />

          {!out && (
          <>
          {app && (
            <div style={{ ...wide, display: "flex", gap: "12px", alignItems: "center", padding: "10px 12px", borderRadius: v("r"), background: v("surface") }}>
              <div style={{ width: "36px", height: "36px", flexShrink: 0, borderRadius: v("r-sm"), background: v("surface2"), display: "flex", alignItems: "center", justifyContent: "center", color: v("dim") }}>
                <Icon name="gamepad" size={19} />
              </div>
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ fontSize: "11.5px", color: v("dim") }}>Now playing</div>
                <div style={{ fontWeight: 600, fontSize: "14px", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>{app.display_name}</div>
              </div>
            </div>
          )}
          {app && (
            <DialogButton className="cd-btn" style={{ ...ghostBtn, ...wide, justifyContent: "center", height: "40px", padding: "0 16px" }} onClick={makeSmoother} disabled={running}>
              <Icon name="gauge" size={17} />
              Make it smoother
            </DialogButton>
          )}

          <Focusable style={{ display: "flex", flexDirection: "column", gap: "10px", ...wide }}>
            <DialogButton className="cd-btn" style={{ ...primaryBtn, ...wide, justifyContent: "center", height: "44px", padding: "0 16px" }} onClick={lookAndAsk}>
              <Icon name="capture" size={18} />
              {hasVoice ? "Look & ask" : "Look at my screen"}
            </DialogButton>
            <ShotChip />
            <Composer compact />
            {speaking && (
              <DialogButton className="cd-btn cd-fade" style={{ ...ghostBtn, ...wide, padding: "0 14px", color: v("accent") }} onClick={() => stopSpeaking()}>
                <Icon name="volume" size={16} />
                <span style={{ flex: 1, textAlign: "left" }}>Speaking</span>
                <Icon name="x" size={15} />
              </DialogButton>
            )}
          </Focusable>

          {asks.map((a) => (
            <AskCard key={a.id} ask={a} answer={answer} compact />
          ))}
          {pendingSignIns().map((r) => (
            <SignInCard key={r.id} req={r} notify={notify} compact />
          ))}

          <Stack gap={8} style={{ marginTop: "2px" }}>
            {(running || said) && <div style={label}>{running ? "Working" : "Last reply"}</div>}
            {running && streaming ? (
              <div style={{ fontSize: "13.5px", color: v("body"), lineHeight: 1.5, maxHeight: "170px", overflow: "hidden" }}>
                <Markdown text={streaming.slice(-500)} accent={v("accent")} focusable={false} />
                <span className="cd-caret" />
              </div>
            ) : running ? (
              <Thinking />
            ) : said ? (
              <Focusable
                onActivate={openChat}
                className="cd-focus-soft"
                style={{ fontSize: "13.5px", color: v("body"), lineHeight: 1.5, maxHeight: "170px", overflow: "hidden", WebkitMaskImage: "linear-gradient(#000 75%, transparent)" }}
              >
                <Markdown text={said.e.text} accent={v("accent")} focusable={false} />
              </Focusable>
            ) : (
              <Focusable style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
                {PRESETS.map((p) => (
                  <DialogButton
                    key={p.text}
                    className="cd-btn"
                    style={{ ...ghostBtn, ...wide, height: "auto", minHeight: "40px", padding: "8px 12px", fontSize: "13px", textAlign: "left" }}
                    onClick={() => submit(p.text)}
                  >
                    <span style={{ color: v("accent") }}>
                      <Icon name={p.icon} size={15} />
                    </span>
                    {p.text}
                  </DialogButton>
                ))}
              </Focusable>
            )}
            {!running && stepCount > 0 && (
              <div style={{ display: "flex", alignItems: "center", gap: "8px", fontSize: "12px", color: v("dim") }}>
                <Icon name="check" size={14} color={v("ok")} />
                {stepCount} {stepCount === 1 ? "step" : "steps"} taken
              </div>
            )}
            <DialogButton className="cd-btn" style={{ ...ghostBtn, ...wide, justifyContent: "center", padding: "0 16px" }} onClick={openChat}>
              Open full chat
              <Icon name="chevronRight" size={15} />
            </DialogButton>
          </Stack>
          </>
          )}
        </Stack>
      </PanelSection>

      {!out && <Jobs />}

      <PanelSection title="Settings">
        {!out && (
        <>
        <PanelSectionRow>
          <DropdownItem
            label="Model"
            description={modelInfo(model).desc}
            rgOptions={MODELS.map((m) => ({ data: m.id, label: m.label }))}
            selectedOption={model}
            onChange={(o) => chooseModel(o.data)}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <DropdownItem
            label="Mode"
            description={modeInfo(mode).desc}
            rgOptions={MODES.map((m) => ({ data: m.id, label: m.label }))}
            selectedOption={mode}
            onChange={(o) => chooseMode(o.data)}
          />
        </PanelSectionRow>
        {canSpeak && (
          <PanelSectionRow>
            <DropdownItem
              label="Spoken replies"
              description={(VOICES.find((x) => x.id === voice) ?? VOICES[0]).desc}
              rgOptions={VOICES.map((x) => ({ data: x.id, label: x.label }))}
              selectedOption={voice}
              onChange={(o) => chooseVoice(o.data)}
            />
          </PanelSectionRow>
        )}
        {hasVoice && (
          <PanelSectionRow>
            <ChordSetting role="ask" />
          </PanelSectionRow>
        )}
        {hasVoice && (
          <PanelSectionRow>
            <ChordSetting role="dictate" />
          </PanelSectionRow>
        )}
        {hasVoice && (
          <PanelSectionRow>
            <MicSetting />
          </PanelSectionRow>
        )}
        {hasVoice && (
          <PanelSectionRow>
            <DropdownItem
              label="Answer pop-up in games"
              description={`How a hold-to-ask answer shows while you play.${compositionHook() ? "" : " This Steam version may hide the caption, so a notification goes out too."}`}
              rgOptions={[
                { data: "both", label: "Caption and notification" },
                { data: "caption", label: "Caption only" },
                { data: "toast", label: "Notification only" },
              ]}
              selectedOption={popup}
              onChange={(o) => {
                popup = o.data;
                setPopupCall(o.data);
                notify();
              }}
            />
          </PanelSectionRow>
        )}
        {!out && (
        <PanelSectionRow>
          <ToggleField
            label="Permission pop-up"
            description="Claude's approval requests pop up over the game with Allow and Deny. Off: they wait in this panel."
            checked={askPopup}
            onChange={(on) => {
              askPopup = on;
              localStorage.setItem("claude-ask-popup", on ? "on" : "off");
              notify();
            }}
          />
        </PanelSectionRow>
        )}
        {!out && <RemoteDebugRow />}
        <PanelSectionRow>
          <ToggleField
            label="A chat per game"
            description="Questions asked in a game go to that game's own chat."
            checked={gameThreads}
            onChange={(on) => {
              gameThreads = on;
              notify();
              setGameThreads(on);
            }}
          />
        </PanelSectionRow>
        </>
        )}
        <PanelSectionRow>
          <ControllerInput />
        </PanelSectionRow>
        <PanelSectionRow>
          <DropdownItem
            label="Theme"
            rgOptions={THEMES.map((t) => ({ data: t.id, label: `${t.name} · ${t.tag}` }))}
            selectedOption={theme}
            onChange={(o) => chooseTheme(o.data)}
          />
        </PanelSectionRow>
        <Stack gap={8} style={{ padding: "10px 0 4px" }}>
          <UpdateRow />
          <SignOutRow />
          {!out && (
          <Focusable style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
            <DialogButton className="cd-btn" style={{ ...ghostBtn, ...wide, padding: "0 14px" }} onClick={teachFpsSlider}>
              <Icon name="gauge" size={16} />
              <span style={{ flex: 1, textAlign: "left" }}>Teach the FPS slider</span>
            </DialogButton>
            <DialogButton className="cd-btn" style={{ ...ghostBtn, ...wide, padding: "0 14px" }} onClick={sendReport}>
              <Icon name="gauge" size={16} />
              <span style={{ flex: 1, textAlign: "left" }}>Send report</span>
            </DialogButton>
            <DialogButton className="cd-btn" style={{ ...ghostBtn, ...wide, padding: "0 14px" }} onClick={reportUploads}>
              <Icon name="gauge" size={16} />
              <span style={{ flex: 1, textAlign: "left" }}>Report uploads</span>
            </DialogButton>
            <DialogButton className="cd-btn" style={{ ...ghostBtn, ...wide, padding: "0 14px" }} onClick={() => perfCheckCall(deckContext())} disabled={running}>
              <Icon name="gauge" size={16} />
              <span style={{ flex: 1, textAlign: "left" }}>Performance check</span>
            </DialogButton>
            <DialogButton className="cd-btn" style={{ ...ghostBtn, ...wide, padding: "0 14px" }} onClick={continueOnPhone}>
              <Icon name="phone" size={16} />
              <span style={{ flex: 1, textAlign: "left" }}>{remoteUrl ? "Linked to phone" : "Continue on phone"}</span>
              <Icon name="chevronRight" size={15} color={v("faint")} />
            </DialogButton>
            <DialogButton className="cd-btn" style={{ ...ghostBtn, ...wide, padding: "0 14px" }} onClick={showChats}>
              <Icon name="plan" size={16} />
              <span style={{ flex: 1, textAlign: "left" }}>Chats</span>
              <Icon name="chevronRight" size={15} color={v("faint")} />
            </DialogButton>
            {history.length > 0 && (
              <DialogButton className="cd-btn" style={{ ...ghostBtn, ...wide, padding: "0 14px" }} onClick={startOver}>
                <Icon name="pencil" size={16} />
                <span style={{ flex: 1, textAlign: "left" }}>New conversation</span>
              </DialogButton>
            )}
          </Focusable>
          )}
          {!out && usage?.unifiedWindows && (
            <div style={{ ...wide, display: "flex", flexDirection: "column", gap: "10px", padding: "12px", borderRadius: v("r"), background: v("sunken") }}>
              <Meter label="Session" w={usage.unifiedWindows.five_hour} />
              <Meter label="Week" w={usage.unifiedWindows.seven_day} />
              {usage.status === "rejected" && <div style={{ fontSize: "12px", color: v("err") }}>Limit reached. Claude is back after the reset.</div>}
            </div>
          )}
          {pluginVersion() && <div style={{ fontSize: "11px", color: v("faint"), textAlign: "center" }}>Claude for {deviceName} v{pluginVersion()} · unofficial · fork of Claude Deck by Ryan Reid</div>}
        </Stack>
      </PanelSection>
    </Root>
  );
}

function TabIcon() {
  return (
    <svg viewBox="0 0 24 24" width="1em" height="1em" fill="none" stroke="currentColor" strokeWidth={2.6} strokeLinecap="round">
      <path d="M12 3v18M3 12h18M5.6 5.6l12.8 12.8M18.4 5.6L5.6 18.4" />
    </svg>
  );
}

export default definePlugin(() => {
  const listeners = handlers.map(([n, f]) => [n, addEventListener(n, f)] as const);
  routerHook.addRoute(CHAT_ROUTE, ChatPage, { exact: true });
  routerHook.addGlobalComponent("ClaudeCaption", Caption);
  routerHook.addGlobalComponent("ClaudeAsk", AskOverGame);
  const removeFonts = installFonts();
  const removeSignIn = installSignInBridge(notify, () => viewers > 0, openChatFromToast);
  const removeSteamHooks = registerSteamHooks();
  // Automation hooks for scripts/deckctl.py (README captures and demos); same actions as the buttons.
  (window as any).__claudeDeck.ui = {
    talk: () => toggleMic(),
    talkChat: () => toggleMic(chatDraft ?? undefined),
    lookAndAsk,
    openChat,
    theme: chooseTheme,
    model: chooseModel,
    mode: chooseMode,
    voice: chooseVoice,
    submit,
    state: () => ({ mic, running, speaking, theme, model, mode, voice, ptt }),
  };
  getState().then((s) => {
    applyState(s);
    notify();
  });
  // Retry: right after a plugin reload the backend may not answer yet, which used to hide the mic.
  const checkVoice = (tries: number) =>
    voiceAvailable()
      .then((ok) => {
        hasVoice = ok;
        notify();
      })
      .catch(() => tries > 0 && setTimeout(() => checkVoice(tries - 1), 1500));
  checkVoice(5);

  return {
    name: "Claude",
    titleView: <div className={staticClasses.Title}>Claude</div>,
    content: <Panel />,
    icon: <TabIcon />,
    alwaysRender: true,
    onDismount() {
      listeners.forEach(([n, l]) => removeEventListener(n, l as any));
      routerHook.removeRoute(CHAT_ROUTE);
      routerHook.removeGlobalComponent("ClaudeCaption");
      routerHook.removeGlobalComponent("ClaudeAsk");
      removeFonts();
      removeSignIn();
      removeSteamHooks();
      if (mic !== "off") micStop();
    },
  };
});
