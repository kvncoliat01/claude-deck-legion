import { addEventListener, callable, removeEventListener, toaster } from "@decky/api";
import { ConfirmModal, DialogButton, Focusable, Navigation, TextField, showModal } from "@decky/ui";
import { useEffect, useState } from "react";
import { ghostBtn, primaryBtn } from "./asks";
import { Icon } from "./icons";
import { qrDataUrl } from "./signin";
import { v } from "./theme";

/** First-run checklist (Claude Code, sign-in, voice) and in-place updates from this fork's updates folder (or GitHub releases). */

export interface SetupStatus {
  claude: boolean;
  version: string | null;
  signed_in: boolean;
  plan: string | null;
  voice: boolean;
  speech: boolean;
  controller: boolean;
  plugin_version: string | null;
}
interface Update {
  current?: string;
  latest?: string;
  update?: boolean;
  url?: string | null;
  notes?: string;
  error?: string;
}

const setupStatus = callable<[], SetupStatus>("setup_status");
const installClaude = callable<[], { ok: boolean; log: string }>("install_claude");
const loginStart = callable<[], { url?: string; drop_url?: string | null; error?: string; log?: string }>("login_start");
const loginFinish = callable<[code: string], { ok?: boolean; error?: string; plan?: string; log?: string }>("login_finish");
const setupVoice = callable<[], { ok: boolean; error?: string }>("setup_voice");
const checkUpdate = callable<[], Update>("check_update");

let status: SetupStatus | null = null;
let fetchedAt = 0;
let update: Update | null = null;
let checkedUpdate = 0;
const listeners = new Set<() => void>();
const changed = () => listeners.forEach((f) => f());

export async function refreshSetup() {
  fetchedAt = Date.now();
  status = await setupStatus().catch(() => status);
  changed();
  return status;
}

/** `claude_auth` from the backend: a reply failed because the login is gone (or sign-in just
 * worked). Flip the UI right away so Sign in shows, then confirm with a fresh status. */
export function onAuthEvent(e: { signed_in: boolean }) {
  if (status && !e?.signed_in) {
    status = { ...status, signed_in: false, plan: null };
    changed();
  }
  refreshSetup();
}

function useSetup() {
  const [, tick] = useState(0);
  useEffect(() => {
    const f = () => tick((t) => t + 1);
    listeners.add(f);
    // The panel stays mounted, so also re-check on later mounts (chat page) once it's a minute old.
    if (!status || Date.now() - fetchedAt > 60e3) refreshSetup();
    if (Date.now() - checkedUpdate > 10 * 60e3) {
      checkedUpdate = Date.now();
      checkUpdate()
        .then((u) => {
          update = u;
          changed();
        })
        .catch(() => {});
    }
    return () => {
      listeners.delete(f);
    };
  }, []);
}

const row = { display: "flex", alignItems: "center", gap: "10px", minHeight: "40px" } as const;
const small = { ...ghostBtn, height: "34px", padding: "0 12px", fontSize: "13px" };

function Check({ ok, label, detail, children }: { ok: boolean; label: string; detail?: string | null; children?: any }) {
  return (
    <Focusable flow-children="horizontal" style={row}>
      <span style={{ color: ok ? v("ok") : v("accent") }}>
        <Icon name={ok ? "check" : "alert"} size={16} />
      </span>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ fontSize: "13.5px" }}>{label}</div>
        {detail && <div style={{ fontSize: "11.5px", color: v("dim") }}>{detail}</div>}
      </div>
      {!ok && children}
    </Focusable>
  );
}

function SignIn({ onDone }: { onDone: () => void }) {
  const [url, setUrl] = useState<string | null>(null);
  const [dropUrl, setDropUrl] = useState<string | null>(null);
  const [phone, setPhone] = useState<"waiting" | "received" | null>(null);
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [log, setLog] = useState("");
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    setUrl(null);
    setDropUrl(null);
    setPhone(null);
    setErr("");
    setLog("");
    setCode("");
    loginStart()
      .then((r) => {
        if (r.url) {
          setUrl(r.url);
          setDropUrl(r.drop_url ?? null);
          if (r.drop_url) setPhone("waiting");
        }
        else {
          setErr(r.error ?? "Couldn't start sign-in");
          setLog(r.log ?? "");
        }
      })
      .catch((e) => setErr(`Couldn't start sign-in: ${e}`));
  }, [attempt]);
  // The code pasted on the phone page (second QR) arrives here, already checked by the backend.
  useEffect(() => {
    const onDrop = (e: { phase: string; ok?: boolean; error?: string; plan?: string }) => {
      if (e.phase === "received") setPhone("received");
      else if (e.phase === "done") {
        setPhone(null);
        setDropUrl(null);
        if (e.ok) {
          toaster.toast({ title: "Signed in to Claude", body: e.plan ? `Plan: ${e.plan}` : "You're all set." });
          onDone();
        } else {
          setUrl(null);
          setErr(e.error ?? "That code didn't work. Try again.");
        }
      }
    };
    addEventListener("claude_login_drop", onDrop);
    return () => {
      removeEventListener("claude_login_drop", onDrop);
    };
  }, []);
  const submit = async () => {
    setBusy(true);
    const r = await loginFinish(code).catch((e) => ({ error: String(e) }) as { ok?: boolean; error?: string; plan?: string; log?: string });
    setBusy(false);
    if (r.ok) {
      toaster.toast({ title: "Signed in to Claude", body: r.plan ? `Plan: ${r.plan}` : "You're all set." });
      onDone();
    } else {
      // The login command has exited by now, so a retry needs a fresh link.
      setUrl(null);
      setErr(r.error ?? "That code didn't work. Try again.");
      setLog(r.log ?? "");
    }
  };
  const retry = (
    <DialogButton className="cd-btn" style={{ ...small, alignSelf: "flex-start" }} onClick={() => setAttempt((a) => a + 1)}>
      Try again
    </DialogButton>
  );
  if (err && !url)
    return (
      <Focusable style={{ display: "flex", flexDirection: "column", gap: "8px", padding: "10px", borderRadius: v("r-sm"), background: v("sunken") }}>
        <div style={{ fontSize: "12.5px", color: v("warn") }}>{err}</div>
        {log && <div style={{ fontSize: "11px", color: v("dim"), fontFamily: v("mono"), whiteSpace: "pre-wrap", wordBreak: "break-word" }}>{log}</div>}
        {retry}
      </Focusable>
    );
  if (!url) return <div style={{ fontSize: "12.5px", color: v("dim") }}>Getting a sign-in link…</div>;
  const qr = qrDataUrl(url);
  const dropQr = dropUrl ? qrDataUrl(dropUrl) : null;
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "10px", padding: "10px", borderRadius: v("r-sm"), background: v("sunken") }}>
      <div style={{ fontSize: "12.5px", color: v("body"), lineHeight: 1.45 }}>
        Scan with your phone (or open it here), sign in, then paste the code it shows you.
      </div>
      {qr && <img src={qr} style={{ width: "150px", height: "150px", alignSelf: "center", background: "#fff", borderRadius: "8px", padding: "4px", imageRendering: "pixelated" }} />}
      {dropQr && (
        <div style={{ display: "flex", gap: "10px", alignItems: "center" }}>
          <img src={dropQr} style={{ width: "96px", height: "96px", background: "#fff", borderRadius: "8px", padding: "4px", imageRendering: "pixelated" }} />
          <div style={{ fontSize: "12px", color: v("dim"), lineHeight: 1.45 }}>
            {phone === "received"
              ? "Got the code from your phone. Signing in…"
              : "Then scan this one to paste the code on your phone instead of typing it here. Same Wi-Fi only; it closes after sign-in or 10 minutes."}
          </div>
        </div>
      )}
      <TextField label="Code" value={code} onChange={(e) => setCode(e.target.value)} />
      {err && <div style={{ fontSize: "12px", color: v("warn") }}>{err}</div>}
      <Focusable flow-children="horizontal" style={{ display: "flex", gap: "8px" }}>
        <DialogButton className="cd-btn" style={{ ...primaryBtn, height: "36px", padding: "0 14px" }} disabled={!code.trim() || busy} onClick={submit}>
          {busy ? "Checking…" : "Sign in"}
        </DialogButton>
        <DialogButton className="cd-btn" style={small} onClick={() => Navigation.NavigateToExternalWeb(url)}>
          Open here
        </DialogButton>
        <DialogButton className="cd-btn" style={small} disabled={busy} onClick={() => setAttempt((a) => a + 1)}>
          New link
        </DialogButton>
      </Focusable>
    </div>
  );
}

/** "Signed out" bar for the top of the full chat page; the panel has the SetupCard instead. */
export function SignInBanner() {
  useSetup();
  const [signing, setSigning] = useState(false);
  if (!status || !status.claude || status.signed_in) return null;
  return (
    <div style={{ boxSizing: "border-box", width: "100%", display: "flex", flexDirection: "column", gap: "8px", padding: "12px", borderRadius: v("r"), background: v("surface"), border: `1px solid ${v("line")}` }}>
      <Check ok={false} label="Signed out of Claude" detail="Sign in with your Claude account (Pro or Max) to keep chatting.">
        {!signing && (
          <DialogButton className="cd-btn" style={small} onClick={() => setSigning(true)}>
            Sign in
          </DialogButton>
        )}
      </Check>
      {signing && (
        <SignIn
          onDone={() => {
            setSigning(false);
            refreshSetup();
          }}
        />
      )}
    </div>
  );
}

/** Shown at the top of the panel until everything works. */
export function SetupCard() {
  useSetup();
  const [busy, setBusy] = useState<string | null>(null);
  const [signing, setSigning] = useState(false);
  const [voiceStep, setVoiceStep] = useState<string | null>(null);
  useEffect(() => {
    const l = addEventListener<[{ step: string; pct?: number; done?: boolean; error?: boolean }]>("claude_setup", (e) => {
      setVoiceStep(e.done ? null : `${e.step}${e.pct != null ? ` · ${e.pct}%` : ""}`);
      if (e.done) {
        if (e.error) toaster.toast({ title: "Voice setup failed", body: e.step });
        refreshSetup();
      }
    });
    return () => removeEventListener("claude_setup", l);
  }, []);
  if (!status || (status.claude && status.signed_in && status.voice)) return null;

  const run = async (name: string, fn: () => Promise<any>) => {
    setBusy(name);
    await fn().catch(() => {});
    setBusy(null);
    refreshSetup();
  };
  return (
    <div style={{ boxSizing: "border-box", width: "100%", display: "flex", flexDirection: "column", gap: "6px", padding: "12px", borderRadius: v("r"), background: v("surface"), border: `1px solid ${v("line")}` }}>
      <div style={{ fontFamily: v("display"), fontSize: "17px", marginBottom: "2px" }}>
        {status.claude && status.voice && !status.signed_in ? "Sign in to Claude" : "Finish setting up"}
      </div>
      <Check ok={status.claude} label="Claude Code" detail={status.claude ? status.version : "Needed to talk to Claude"}>
        <DialogButton className="cd-btn" style={small} disabled={!!busy} onClick={() => run("claude", installClaude)}>
          {busy === "claude" ? "Installing…" : "Install"}
        </DialogButton>
      </Check>
      {status.claude && (
        <Check ok={status.signed_in} label="Signed in" detail={status.signed_in ? status.plan : "Use your Claude account (Pro or Max)"}>
          {!signing && (
            <DialogButton className="cd-btn" style={small} onClick={() => setSigning(true)}>
              Sign in
            </DialogButton>
          )}
        </Check>
      )}
      {signing && !status.signed_in && (
        <SignIn
          onDone={() => {
            setSigning(false);
            refreshSetup();
          }}
        />
      )}
      <Check ok={status.voice} label="Voice" detail={voiceStep ?? (status.voice ? "Talk and listen" : "Optional: about 250 MB")}>
        <DialogButton className="cd-btn" style={small} disabled={!!busy || !!voiceStep} onClick={() => run("voice", setupVoice)}>
          {voiceStep ? "Working…" : "Set up"}
        </DialogButton>
      </Check>
    </div>
  );
}

/** "Update to vX" row for Settings, when GitHub has a newer release. */
const downloadUpdate = callable<[], { path?: string; sha256?: string; version?: string; error?: string; up_to_date?: boolean; current?: string }>(
  "download_update",
);

const vnum = (s?: string | null) => (s ?? "").match(/\d+/g)?.slice(0, 4).map(Number) ?? [];
/** a > b for dotted versions ("1.0.10" > "1.0.9"). */
function newer(a?: string | null, b?: string | null) {
  const x = vnum(a), y = vnum(b);
  for (let i = 0; i < Math.max(x.length, y.length); i++) if ((x[i] ?? 0) !== (y[i] ?? 0)) return (x[i] ?? 0) > (y[i] ?? 0);
  return false;
}

/** Settings > Check for updates: looks at this fork's updates folder and GitHub releases, and installs a newer
 *  version only after the user confirms in Decky's own "Update Claude?" prompt. */
export function UpdateRow() {
  useSetup();
  const [busy, setBusy] = useState<"check" | "install" | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const check = async () => {
    setBusy("check");
    setNote(null);
    const u = await checkUpdate().catch((e) => ({ error: String(e) }) as Update);
    checkedUpdate = Date.now();
    update = u;
    setBusy(null);
    if (u.error) setNote(u.error);
    else if (!u.update) setNote(`You're up to date (v${u.current}).`);
    changed();
  };
  const install = async () => {
    setBusy("install");
    setNote("Downloading the update…");
    const r = await downloadUpdate().catch(
      (e) => ({ error: String(e) }) as { error: string; path?: string; sha256?: string; version?: string; up_to_date?: boolean; current?: string },
    );
    setBusy(null);
    if (!r.path) {
      if (r.up_to_date) {
        // Already installed (the button was left over from before the update): drop it.
        update = { current: r.current, latest: r.current, update: false };
        checkedUpdate = Date.now();
        changed();
        refreshSetup();
      }
      setNote(r.error ?? "Download failed.");
      return;
    }
    setNote(null);
    // After Decky installs it, the plugin reloads; if this panel stays open, re-check shortly so
    // the button doesn't linger for a version that's already installed.
    setTimeout(() => {
      refreshSetup().then(() => changed());
      checkUpdate()
        .then((u) => ((update = u), (checkedUpdate = Date.now()), changed()))
        .catch(() => {});
    }, 8000);
    // Decky shows its own "Update Claude?" confirmation; nothing is installed unless the user confirms.
    (window as any).DeckyBackend.call("utilities/install_plugin", r.path, "Claude", r.version, r.sha256 ?? null, 2).catch((e: any) =>
      toaster.toast({ title: "Update failed", body: String(e) }),
    );
  };
  // Never offer a version that's already installed (or older), whatever an earlier check said.
  const installed = status?.plugin_version ?? update?.current ?? null;
  const has = !!(update?.update && update.url && newer(update.latest, installed));
  return (
    <Focusable style={{ display: "flex", flexDirection: "column", gap: "6px", width: "100%" }}>
      {has ? (
        <DialogButton className="cd-btn" style={{ ...primaryBtn, width: "100%", boxSizing: "border-box", justifyContent: "center" }} onClick={install} disabled={!!busy}>
          <Icon name="download" size={16} />
          {busy === "install" ? "Downloading…" : `Update to v${update!.latest}`}
        </DialogButton>
      ) : (
        <DialogButton className="cd-btn" style={{ ...ghostBtn, width: "100%", boxSizing: "border-box", justifyContent: "center" }} onClick={check} disabled={!!busy}>
          <Icon name="download" size={16} />
          {busy === "check" ? "Checking…" : "Check for updates"}
        </DialogButton>
      )}
      {has && update?.notes && <div style={{ fontSize: "11.5px", color: v("dim"), whiteSpace: "pre-wrap", maxHeight: "90px", overflow: "hidden" }}>{update.notes}</div>}
      {note && <div style={{ fontSize: "12px", color: v("dim"), textAlign: "center" }}>{note}</div>}
    </Focusable>
  );
}

const signOutCall = callable<[], { ok?: boolean; error?: string }>("sign_out");

/** Settings > Sign out: asks first, stops Claude, signs Claude Code out, and brings back the
 *  sign-in card. */
export function SignOutRow() {
  useSetup();
  const [busy, setBusy] = useState(false);
  if (!status?.signed_in) return null;
  const run = async () => {
    setBusy(true);
    const r = await signOutCall().catch((e) => ({ error: String(e) }) as { ok?: boolean; error?: string });
    setBusy(false);
    if (r.ok) {
      status = status ? { ...status, signed_in: false, plan: null } : status;
      changed();
      toaster.toast({ title: "Signed out of Claude", body: "Sign in again from the card at the top." });
      refreshSetup();
    } else toaster.toast({ title: "Sign out didn't finish", body: r.error ?? "Try again." });
  };
  const ask = () =>
    showModal(
      <ConfirmModal
        strTitle="Sign out of Claude?"
        strDescription="This stops the current reply and signs Claude Code out on this handheld. Your chats stay. You can sign in again any time."
        strOKButtonText="Sign out"
        onOK={run}
      />,
    );
  return (
    <DialogButton className="cd-btn" style={{ ...ghostBtn, width: "100%", boxSizing: "border-box", justifyContent: "center" }} onClick={ask} disabled={busy}>
      <Icon name="x" size={16} />
      {busy ? "Signing out…" : "Sign out"}
    </DialogButton>
  );
}

/** True once we know Claude can't be used yet (not installed or not signed in), so the panel
 *  shows the setup/sign-in card and only the settings that work without an account. Re-renders
 *  the caller when that changes. */
export function useSignedOut() {
  useSetup();
  return !!status && (!status.claude || !status.signed_in);
}

export function pluginVersion() {
  return status?.plugin_version ?? null;
}
