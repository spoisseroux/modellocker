import React from "react";
import {
  AbsoluteFill, Audio, Img, Sequence, continueRender, delayRender, interpolate, random, spring, staticFile, useCurrentFrame, useVideoConfig, Easing,
} from "remotion";
import TL from "../timeline.json";

// Brand tokens (docs/brand/README.md)
const C = {
  paper: "#f7f6f2", surface: "#ffffff", ink: "#16171a", muted: "#676b72", line: "#e4e2db", accent: "#33363b",
  ok: "#1d7347", okSoft: "#e5f2ea", warn: "#8a5800", warnSoft: "#fbf0d9", bad: "#b3261e", badSoft: "#f9e3e1",
  gpu1: "#33363b", gpu2: "#0f9bb5", ram: "#b8b2a6",
};
const RAIN = ["#ff3d6e", "#ff9a1f", "#ffd84d", "#3ddc84", "#22b8ff", "#6b5bff", "#d64bff"];
const MONO = "ui-monospace, 'SF Mono', 'Cascadia Mono', Consolas, monospace";

// Scene starts and every sound-effect frame live in timeline.json, shared with soundtrack.py, so picture and sound
// stay locked. 120 bpm: a beat is 15 frames and every cut lands on one.
const S = TL.scenes;
export const TOTAL = TL.total;
const CUTS = [S.hook, S.lib, S.fit, S.connect, S.end];

const Fonts = () => (
  <style>{`
    @font-face{font-family:Inter;src:url(${staticFile("Inter-Regular.ttf")});font-weight:400}
    @font-face{font-family:Inter;src:url(${staticFile("Inter-Medium.ttf")});font-weight:500}
    @font-face{font-family:Inter;src:url(${staticFile("Inter-SemiBold.ttf")});font-weight:600}
    @font-face{font-family:Inter;src:url(${staticFile("Inter-Bold.ttf")});font-weight:700}
    @font-face{font-family:Inter;src:url(${staticFile("Inter-ExtraBold.ttf")});font-weight:800}
  `}</style>
);

const clamp = { extrapolateLeft: "clamp", extrapolateRight: "clamp" } as const;
const ease = Easing.bezier(0.2, 0.8, 0.2, 1);
const fadeUp = (f: number, start: number, dist = 30, dur = 16) => ({
  opacity: interpolate(f, [start, start + dur], [0, 1], clamp),
  transform: `translateY(${interpolate(f, [start, start + dur], [dist, 0], { ...clamp, easing: ease })}px)`,
});
const useSpring = (delay: number, config: object = { damping: 14, mass: 0.7 }) => {
  const f = useCurrentFrame(); const { fps } = useVideoConfig();
  return spring({ frame: f - delay, fps, config });
};
// a short decaying shake after frame `at`
const shake = (f: number, at: number, amp = 10, len = 12) => {
  const t = f - at;
  return t < 0 || t > len ? 0 : Math.sin(t * 2.6) * amp * (1 - t / len);
};

// ---------- building blocks ----------

// words rise out of a mask one after another, on a spring
const Words: React.FC<{ text: string; start: number; step?: number; color?: string }> = ({ text, start, step = 3, color }) => {
  const f = useCurrentFrame(); const { fps } = useVideoConfig();
  return (
    <>
      {text.split(" ").map((w, i) => {
        const p = spring({ frame: f - start - i * step, fps, config: { damping: 15, mass: 0.55 } });
        return (
          <React.Fragment key={i}>
            {i > 0 && " "}
            <span style={{ display: "inline-block", overflow: "hidden", verticalAlign: "top", padding: "0 .04em .14em", margin: "0 -.04em -.14em" }}>
              <span style={{ display: "inline-block", color, transform: `translateY(${(1 - p) * 110}%) rotate(${(1 - p) * 6}deg)`, opacity: Math.min(1, p * 2) }}>{w}</span>
            </span>
          </React.Fragment>
        );
      })}
    </>
  );
};

// the logo, drawn inline so its right eye can wink at frame `wink`: the eye folds shut along the face's slope
let LOGO_SVG: string | null = null;
const Logo: React.FC<{ size: number; wink?: number; style?: React.CSSProperties }> = ({ size, wink, style }) => {
  const f = useCurrentFrame();
  const [svg, setSvg] = React.useState(LOGO_SVG);
  const [handle] = React.useState(() => (LOGO_SVG ? null : delayRender("logo")));
  React.useEffect(() => {
    if (LOGO_SVG) return;
    fetch(staticFile("logo.svg")).then((r) => r.text()).then((t) => { LOGO_SVG = t; setSvg(t); if (handle !== null) continueRender(handle); });
  }, [handle]);
  const t = wink === undefined ? -1 : f - wink;
  const shut = t < 0 ? 0 : t < 4 ? t / 4 : t < 8 ? 1 : t < 14 ? 1 - (t - 8) / 6 : 0;
  const k = 1 - 0.88 * shut;
  const eye = `<polygon transform="translate(352.45 249.75) matrix(1 ${(-0.5 * (1 - k)).toFixed(3)} 0 ${k.toFixed(3)} 0 0) translate(-352.45 -249.75)" stroke="#1e1e28" stroke-width="${(10 * shut).toFixed(2)}" stroke-linejoin="round" points="364.7,243.6`;
  const html = (svg ?? "").replace("<svg ", '<svg width="100%" height="100%" ').replace('<polygon points="364.7,243.6', eye);
  return <div style={{ width: size, height: size, flex: "none", transform: `rotate(${-5 * shut}deg) scale(${1 + 0.04 * shut})`, ...style }}
    dangerouslySetInnerHTML={{ __html: html }} />;
};

const Brand: React.FC<{ size?: number; mark?: boolean; wink?: number }> = ({ size = 44, mark = true, wink }) => (
  <div style={{ display: "flex", alignItems: "center", gap: size * 0.3 }}>
    {mark && <Logo size={size} wink={wink} />}
    <div style={{ fontSize: size * 0.62, color: C.ink, letterSpacing: "-0.02em" }}>
      <span style={{ fontWeight: 500 }}>Model</span><span style={{ fontWeight: 800 }}>Locker</span>
    </div>
  </div>
);

// plain paper with a little film grain: the interface is the picture, so nothing coloured sits behind it
const Backdrop: React.FC<{ wide: boolean }> = ({ wide }) => {
  const f = useCurrentFrame();
  const grain = `url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='240' height='240'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='.9' numOctaves='2' stitchTiles='stitch'/%3E%3C/filter%3E%3Crect width='100%25' height='100%25' filter='url(%23n)'/%3E%3C/svg%3E")`;
  const g = Math.floor(f / 2);
  return (
    <AbsoluteFill style={{ background: C.paper, overflow: "hidden" }}>
      <AbsoluteFill style={{ backgroundImage: grain, opacity: 0.07, backgroundPosition: `${random(`gx${g}`) * 240}px ${random(`gy${g}`) * 240}px`, mixBlendMode: "multiply" }} />
      <AbsoluteFill style={{ background: `radial-gradient(ellipse at 50% 45%, transparent ${wide ? 55 : 50}%, rgba(40,35,25,.09))` }} />
    </AbsoluteFill>
  );
};

// a dark panel with a rainbow edge sweeps across each cut; the scene changes underneath it
const Wipe: React.FC<{ at: number }> = ({ at }) => {
  const f = useCurrentFrame(); const { width } = useVideoConfig();
  if (f < at - 8 || f > at + 8) return null;
  const p = interpolate(f, [at - 8, at + 8], [-1.45, 1.45], { ...clamp, easing: Easing.bezier(0.75, 0, 0.25, 1) });
  return (
    <div style={{ position: "absolute", top: -200, bottom: -200, left: -width * 0.2, width: width * 1.4, zIndex: 50,
      transform: `translateX(${p * width}px) skewX(-14deg)`, background: C.ink }}>
      <div style={{ position: "absolute", right: -26, top: 0, bottom: 0, width: 26, background: `linear-gradient(180deg, ${RAIN.join(",")})` }} />
      <div style={{ position: "absolute", left: -14, top: 0, bottom: 0, width: 14, background: `linear-gradient(180deg, ${[...RAIN].reverse().join(",")})` }} />
    </div>
  );
};

// confetti-like burst of rainbow dots from a point
const Burst: React.FC<{ at: number; x: number; y: number; n?: number; reach?: number }> = ({ at, x, y, n = 16, reach = 150 }) => {
  const f = useCurrentFrame(); const t = f - at;
  if (t < 0 || t > 26) return null;
  return (
    <>
      {Array.from({ length: n }).map((_, i) => {
        const a = (i / n) * Math.PI * 2 + random(`a${at}${i}`) * 0.5;
        const d = interpolate(t, [0, 20], [0, reach * (0.6 + random(`d${at}${i}`) * 0.6)], { ...clamp, easing: Easing.out(Easing.cubic) });
        const s = (i % 3 === 0 ? 14 : 9) * (1 - t / 28);
        return <div key={i} style={{ position: "absolute", left: x + Math.cos(a) * d - s / 2, top: y + Math.sin(a) * d - s / 2 + t * t * 0.08,
          width: s, height: i % 4 === 0 ? s * 0.45 : s, borderRadius: i % 4 === 0 ? 2 : "50%", background: RAIN[i % RAIN.length],
          opacity: interpolate(t, [14, 26], [1, 0], clamp), transform: `rotate(${a + t * 0.3}rad)`, zIndex: 20 }} />;
      })}
    </>
  );
};

// an expanding rainbow ring
const Ring: React.FC<{ at: number; size: number }> = ({ at, size }) => {
  const f = useCurrentFrame(); const t = f - at;
  if (t < 0 || t > 24) return null;
  const s = interpolate(t, [0, 24], [0.4, 2.2], { ...clamp, easing: Easing.out(Easing.cubic) });
  return <div style={{ position: "absolute", left: "50%", top: "50%", width: size, height: size, marginLeft: -size / 2, marginTop: -size / 2,
    borderRadius: "50%", transform: `scale(${s})`, opacity: interpolate(t, [6, 24], [0.9, 0], clamp),
    background: `conic-gradient(${[...RAIN, RAIN[0]].join(",")})`,
    WebkitMask: "radial-gradient(circle, transparent 64%, #000 65%, #000 70%, transparent 71%)" }} />;
};

const Window: React.FC<{ url: string; width: number; children: React.ReactNode; style?: React.CSSProperties }> = ({ url, width, children, style }) => (
  <div style={{ width, borderRadius: 22, overflow: "hidden", background: C.surface, border: "1px solid rgba(0,0,0,.08)",
    boxShadow: "0 2px 0 rgba(0,0,0,.04), 0 40px 100px rgba(30,20,60,.28)", ...style }}>
    <div style={{ height: 40, background: "#ecebe7", display: "flex", alignItems: "center", gap: 9, paddingLeft: 18, borderBottom: "1px solid #dddcd6" }}>
      {[0, 1, 2].map((i) => <i key={i} style={{ width: 13, height: 13, borderRadius: 7, background: "#d6d4cd", display: "block" }} />)}
      <b style={{ marginLeft: 20, fontWeight: 500, fontSize: 16, color: "#7a7d83", background: C.paper, padding: "4px 16px", borderRadius: 7 }}>{url}</b>
    </div>
    {children}
  </div>
);

// caption + visual, stacked (4:5) or side by side (16:9)
const Layout: React.FC<{ wide: boolean; kicker: string; lines: [string, string]; soft?: boolean; body?: string; children: React.ReactNode }> =
  ({ wide, kicker, lines, soft, body, children }) => {
    const f = useCurrentFrame();
    const ls = interpolate(f, [2, 20], [0.4, 0.08], { ...clamp, easing: ease });
    const text = (
      <div style={{ width: wide ? 560 : 912, flexShrink: 0 }}>
        <div style={{ opacity: interpolate(f, [2, 12], [0, 1], clamp), fontSize: 24, fontWeight: 700, color: C.accent, letterSpacing: `${ls}em`,
          textTransform: "uppercase", display: "flex", alignItems: "center", gap: 14 }}>
          <i style={{ display: "block", height: 4, borderRadius: 2, width: interpolate(f, [4, 18], [0, 36], { ...clamp, easing: ease }),
            background: `linear-gradient(90deg, ${RAIN.slice(0, 5).join(",")})` }} />{kicker}
        </div>
        <div style={{ fontSize: wide ? 58 : 66, fontWeight: 800, letterSpacing: "-0.035em", lineHeight: 1.05, marginTop: 14, color: C.ink }}>
          <div><Words text={lines[0]} start={6} /></div>
          <div><Words text={lines[1]} start={12} color={soft ? C.muted : undefined} /></div>
        </div>
        {body && <div style={{ ...fadeUp(f, 20), fontSize: wide ? 25 : 28, lineHeight: 1.42, color: "#4d5158", marginTop: 22 }}>{body}</div>}
      </div>
    );
    return (
      <AbsoluteFill style={wide
        ? { flexDirection: "row", alignItems: "center", padding: "0 80px 0 90px", gap: 56 }
        : { flexDirection: "column", padding: "120px 64px 0 84px", gap: 48 }}>
        {text}
        <div style={{ flex: 1, position: "relative", display: "flex", justifyContent: wide ? "center" : "flex-start", alignItems: wide ? "center" : "flex-start" }}>{children}</div>
      </AbsoluteFill>
    );
  };

// ---------- scenes ----------

const Title: React.FC<{ wide: boolean }> = ({ wide }) => {
  const f = useCurrentFrame();
  const pop = useSpring(4, { damping: 9, mass: 0.7, stiffness: 140 });
  const squash = 1 + Math.sin(Math.min(1, Math.max(0, (f - 8) / 10)) * Math.PI) * 0.08;
  const push = interpolate(f, [0, S.hook], [1, 1.06], clamp);
  return (
    <AbsoluteFill style={{ alignItems: "center", justifyContent: "center", flexDirection: "column", textAlign: "center", transform: `scale(${push})` }}>
      <div style={{ position: "relative", width: 170, height: 170 }}>
        <Ring at={10} size={200} />
        <div style={{ transform: `translateY(${(1 - pop) * -260}px) scale(${pop * squash}, ${pop / squash}) rotate(${(1 - pop) * -30}deg)` }}>
          <Logo size={170} wink={72} />
        </div>
        <Burst at={10} x={85} y={85} n={18} reach={190} />
      </div>
      <div style={{ ...fadeUp(f, 14), marginTop: 30 }}><Brand size={96} mark={false} /></div>
      <div style={{ fontSize: wide ? 92 : 80, fontWeight: 800, letterSpacing: "-0.04em", lineHeight: 1.06, marginTop: 50 }}>
        <div><Words text="Manage your local AI models." start={22} step={3} /></div>
        <div><Words text="Serve them across your network." start={34} step={3} color={C.muted} /></div>
      </div>
    </AbsoluteFill>
  );
};

// a padlock whose shackle drops shut at `at`
const Lock: React.FC<{ at: number; size: number }> = ({ at, size }) => {
  const f = useCurrentFrame(); const { fps } = useVideoConfig();
  const shut = spring({ frame: f - at, fps, config: { damping: 10, mass: 0.5, stiffness: 260 } });
  const on = f >= at;
  const col = on ? C.ok : "#9a9da3";
  return (
    <svg width={size} height={size} viewBox="0 0 40 40" style={{ overflow: "visible" }}>
      <path d="M12 19 V13 a8 8 0 0 1 16 0 V19" fill="none" stroke={col} strokeWidth="4.2" strokeLinecap="round"
        transform={`translate(0 ${-7 * (1 - shut)}) rotate(${-24 * (1 - shut)} 28 19)`} />
      <rect x="7" y="18" width="26" height="19" rx="5" fill={col} />
      <circle cx="20" cy="26.5" r="2.6" fill="#fff" /><rect x="18.9" y="27" width="2.2" height="5" rx="1.1" fill="#fff" />
    </svg>
  );
};

// why it matters: things that happen to models you don't keep yourself, then a model locked in your own copy
const Hook: React.FC<{ wide: boolean }> = ({ wide }) => {
  const f = useCurrentFrame(); const { fps } = useVideoConfig();
  const items = ["Models get deleted.", "Repos go private.", "Files change, same name."];
  const CARD = 72, LOCK = 95, L1 = 110, L2 = 124;
  const card = spring({ frame: f - CARD, fps, config: { damping: 13, mass: 0.8 } });
  const a1 = spring({ frame: f - L1, fps, config: { damping: 11, mass: 0.7 } });
  const a2 = spring({ frame: f - L2, fps, config: { damping: 11, mass: 0.7 } });
  const locked = f >= LOCK;
  const fs = wide ? 70 : 60;
  const cw = wide ? 920 : 880;
  // the struck lines step back once the card arrives, so the card and the answer own the frame
  const back = interpolate(f, [CARD, CARD + 14], [0, 1], { ...clamp, easing: ease });
  return (
    <AbsoluteFill style={{ alignItems: "center", justifyContent: "center",
      transform: `translate(${shake(f, 4, 8) + shake(f, 26, 8) + shake(f, 48, 8) + shake(f, LOCK, 6, 8)}px, 0)` }}>
      <div style={{ display: "flex", flexDirection: "column", alignItems: "center", gap: wide ? 12 : 16,
        transform: `scale(${1 - 0.12 * back})`, marginBottom: wide ? 44 - 30 * back : 52 - 30 * back }}>
        {items.map((t, i) => {
          const at = 4 + i * 22;
          const p = spring({ frame: f - at, fps, config: { damping: 13, mass: 0.6 } });
          const dim = Math.min(interpolate(f, [at + 20, at + 30], [1, 0.4], clamp), interpolate(f, [CARD, CARD + 10], [1, 0.2], clamp));
          return (
            <div key={t} style={{ display: "flex", alignItems: "center", gap: 22, opacity: Math.min(1, p * 2) * dim,
              transform: `scale(${1.5 - 0.5 * p})` }}>
              <div style={{ width: fs * 0.8, height: fs * 0.8, flex: "none", borderRadius: 14, background: C.badSoft, color: C.bad,
                display: "grid", placeItems: "center", fontSize: fs * 0.46, fontWeight: 800 }}>✕</div>
              <div style={{ fontSize: fs, fontWeight: 800, letterSpacing: "-0.04em", lineHeight: 1.05, position: "relative" }}>
                {t}
                <i style={{ position: "absolute", left: 0, top: "54%", height: 6, borderRadius: 4, background: C.bad, opacity: 0.85,
                  width: `${interpolate(f, [at + 12, at + 20], [0, 100], { ...clamp, easing: ease })}%` }} />
              </div>
            </div>
          );
        })}
      </div>
      {/* the model, safe in your own archive */}
      <div style={{ width: cw, boxSizing: "border-box", display: "flex", alignItems: "center", gap: 28, position: "relative",
        background: C.surface, borderRadius: 28, padding: "30px 38px",
        border: `4px solid ${locked ? C.ok : C.line}`, boxShadow: locked ? "0 30px 80px rgba(20,90,50,.28)" : "0 30px 80px rgba(30,20,60,.2)",
        opacity: Math.min(1, card * 2),
        transform: `translateY(${(1 - card) * -160}px) rotate(${(1 - card) * -5}deg) scale(${locked ? interpolate(f, [LOCK, LOCK + 4, LOCK + 10], [1, 1.04, 1], clamp) : 1})` }}>
        <Img src={staticFile("logo.svg")} style={{ width: 92, height: 92 }} />
        <div style={{ flex: 1, minWidth: 0 }}>
          <div style={{ fontSize: 48, fontWeight: 800, letterSpacing: "-0.025em", lineHeight: 1.05 }}>Qwen4-35B-A3B</div>
          <div style={{ fontFamily: MONO, fontSize: 24, color: C.muted, marginTop: 8 }}>IQ4_XS.gguf · 29.8 GB · commit beca70c</div>
          <div style={{ fontSize: 26, fontWeight: 700, marginTop: 10, color: locked ? C.ok : C.muted }}>
            {locked ? "✓ Kept at this commit" : "Archiving…"}
          </div>
        </div>
        <Lock at={LOCK} size={104} />
        <Burst at={LOCK} x={cw - 90} y={70} n={20} reach={200} />
      </div>
      <div style={{ marginTop: wide ? 44 : 52, textAlign: "center", fontSize: wide ? 60 : 58, fontWeight: 800, letterSpacing: "-0.035em", lineHeight: 1.1 }}>
        <div style={{ transform: `translateY(${(1 - a1) * 30}px)`, opacity: Math.min(1, a1 * 2) }}>Your own local copy.</div>
        <div style={{ color: C.muted, transform: `translateY(${(1 - a2) * 30}px)`, opacity: Math.min(1, a2 * 2) }}>Auto-update, or lock it.</div>
      </div>
    </AbsoluteFill>
  );
};

// the library, centered and large enough to read, pushing in from its centre
const Library: React.FC<{ wide: boolean }> = ({ wide }) => {
  const f = useCurrentFrame(); const { fps } = useVideoConfig();
  const w = wide ? 1500 : 952;
  const shown = wide ? 1150 : 720;                     // CSS px of the 1440-wide page across the window
  const h = wide ? 700 : 860;
  const top = wide ? 330 : 440;
  const enter = spring({ frame: f - 2, fps, config: { damping: 16, mass: 0.9 } });
  const push = interpolate(f, [30, 175], [1, 1.07], { ...clamp, easing: Easing.inOut(Easing.cubic) });
  const ls = interpolate(f, [2, 20], [0.4, 0.08], { ...clamp, easing: ease });
  return (
    <AbsoluteFill>
      <div style={{ position: "absolute", left: wide ? 90 : 84, right: 84, top: wide ? 128 : 120 }}>
        <div style={{ opacity: interpolate(f, [2, 12], [0, 1], clamp), fontSize: 24, fontWeight: 700, color: C.accent, letterSpacing: `${ls}em`,
          textTransform: "uppercase", display: "flex", alignItems: "center", gap: 14 }}>
          <i style={{ display: "block", height: 4, borderRadius: 2, width: interpolate(f, [4, 18], [0, 36], { ...clamp, easing: ease }),
            background: `linear-gradient(90deg, ${RAIN.slice(0, 5).join(",")})` }} />Your archive
        </div>
        <div style={{ fontSize: wide ? 60 : 66, fontWeight: 800, letterSpacing: "-0.035em", lineHeight: 1.05, marginTop: 12 }}>
          {wide ? <Words text="Every version pinned and checked." start={6} /> : <><div><Words text="Every version pinned" start={6} /></div><div><Words text="and checked." start={12} /></div></>}
        </div>
        <div style={{ ...fadeUp(f, 18), fontSize: wide ? 26 : 28, lineHeight: 1.4, color: "#4d5158", marginTop: 16, maxWidth: wide ? 1500 : 900 }}>
          Pinned to an upstream commit, checked against the hashes its source publishes.
        </div>
      </div>
      <div style={{ position: "absolute", top, left: 0, right: 0, display: "flex", justifyContent: "center", perspective: 2400 }}>
        <div style={{ position: "relative", width: w, opacity: Math.min(1, enter * 1.6), transformOrigin: "50% 40%",
          transform: `translateY(${(1 - enter) * 300}px) rotateX(${(1 - enter) * 26}deg) scale(${push})` }}>
          <Window url="nas:8770" width={w}>
            <div style={{ overflow: "hidden", height: h, position: "relative" }}>
              <Img src={staticFile("library.png")} style={{ width: w * 1440 / shown }} />
            </div>
          </Window>
        </div>
      </div>
    </AbsoluteFill>
  );
};

// a machine card with placement bars, drawn like the app's "Runs on" panel
type Bar = { label: string; used: number; cap: number; color: string; hatch?: boolean };
const MachineCard: React.FC<{ name: string; spec: string; bars: Bar[]; level: "gpu" | "offload" | "no"; tps?: number; delay: number; width: number }> =
  ({ name, spec, bars, level, tps, delay, width }) => {
    const f = useCurrentFrame() - delay; const { fps } = useVideoConfig();
    const inn = spring({ frame: f, fps, config: { damping: 13, mass: 0.7 } });
    const p = spring({ frame: f - 8, fps, config: { damping: 18, mass: 1.1 } });
    const badge = { gpu: ["Full speed on the GPU", C.okSoft, C.ok], offload: ["Runs with part in RAM", C.warnSoft, C.warn], no: ["✕ Too big for this machine", C.badSoft, C.bad] }[level];
    const nope = level === "no" ? shake(f, 22, 12, 14) : 0;
    return (
      <div style={{ width, background: C.surface, border: `1px solid ${C.line}`, borderRadius: 18, padding: "22px 26px",
        boxShadow: "0 16px 44px rgba(30,20,60,.12)", opacity: Math.min(1, inn * 2),
        transform: `translateX(${(1 - inn) * 260 + nope}px) rotate(${(1 - inn) * 5}deg)` }}>
        <div style={{ display: "flex", alignItems: "baseline", justifyContent: "space-between" }}>
          <div style={{ fontSize: 30, fontWeight: 700, letterSpacing: "-0.02em" }}>{name}</div>
          <div style={{ fontSize: 19, color: C.muted, fontFamily: MONO }}>{spec}</div>
        </div>
        <div style={{ display: "inline-block", marginTop: 12, background: badge[1], color: badge[2], fontWeight: 600, fontSize: 20, padding: "5px 14px", borderRadius: 999,
          transform: `scale(${level === "no" ? interpolate(f, [20, 24, 30], [1, 1.12, 1], clamp) : 1})` }}>{level === "no" ? badge[0] : `● ${badge[0]}`}</div>
        {bars.map((b, i) => (
          <div key={i} style={{ marginTop: 16 }}>
            <div style={{ display: "flex", justifyContent: "space-between", fontSize: 21 }}>
              <span style={{ fontWeight: 500 }}>{b.label}</span>
              <span style={{ fontFamily: MONO, color: C.muted, fontSize: 19 }}>{(b.used * Math.min(1, p)).toFixed(1)} of {b.cap.toFixed(1)} GB</span>
            </div>
            <div style={{ height: 12, borderRadius: 6, background: "#efeee9", marginTop: 7 }}>
              <div style={{ height: "100%", width: `${Math.min(100, (b.used / b.cap) * 100 * p)}%`, borderRadius: 6, background: b.hatch
                ? `repeating-linear-gradient(135deg, ${b.color} 0 6px, #d9d4ca 6px 12px)` : b.color, boxShadow: p > 0.05 && !b.hatch ? `0 0 14px ${b.color}66` : "none" }} />
            </div>
          </div>
        ))}
        {tps !== undefined && (
          <div style={{ marginTop: 16, display: "flex", alignItems: "baseline", gap: 12 }}>
            <span style={{ fontSize: 22, color: "#c08a00" }}>⚡</span>
            <span style={{ fontFamily: MONO, fontSize: 38, fontWeight: 600 }}>~{Math.round(tps * Math.min(1, p))} tok/s</span>
            <span style={{ fontSize: 18, color: C.muted }}>estimated</span>
          </div>
        )}
        {level === "no" && <div style={{ marginTop: 14, fontSize: 21, color: C.muted }}>Needs 32 GB; this laptop has 18 GB for the GPU.</div>}
      </div>
    );
  };

const Fit: React.FC<{ wide: boolean }> = ({ wide }) => {
  const f = useCurrentFrame();
  const w = wide ? 760 : 900;
  return (
    <Layout wide={wide} kicker="Every machine" lines={["Know what runs where.", "And how fast."]} soft
      body={wide ? "See if a model fits each computer, and how fast it will run." : undefined}>
      <div style={{ display: "flex", flexDirection: "column", gap: wide ? 18 : 22, zoom: wide ? 1.1 : 1.04 }}>
        {!wide && <div style={{ ...fadeUp(f, 10), fontSize: 26, color: C.muted, marginTop: -26 }}>Qwen4-35B-A3B · 32 GB with working memory</div>}
        <MachineCard name="workstation" spec="2× RTX 3090 · 128 GB" level="gpu" tps={85} delay={9} width={w}
          bars={[{ label: "RTX 3090", used: 16.1, cap: 24, color: C.gpu1 }, { label: "RTX 3090", used: 16.1, cap: 24, color: C.gpu2 }]} />
        <MachineCard name="my-pc" spec="RTX 4070 Ti SUPER · 64 GB" level="offload" tps={18} delay={23} width={w}
          bars={[{ label: "RTX 4070 Ti SUPER", used: 16, cap: 16, color: C.gpu1 }, { label: "System RAM", used: 16.3, cap: 52, color: C.ram, hatch: true }]} />
        <MachineCard name="laptop" spec="Apple M3 Pro · 18 GB" level="no" delay={37} width={w} bars={[]} />
      </div>
    </Layout>
  );
};

// one archive, every machine: an alias resolves per machine and each pulls over your network
type Node = { name: string; client: string; model: string; detail: string; done: number };
const NODES: Node[] = [
  { name: "workstation", client: "Ollama", model: "Qwen4-35B-A3B", detail: "best-coding · ~85 tok/s est.", done: 70 },
  { name: "my-pc", client: "ComfyUI", model: "FLUX.1-dev Q8_0", detail: "12.7 GB · image", done: 82 },
  { name: "laptop", client: "LM Studio", model: "gemma-4-E4B", detail: "best-general:laptop · fits", done: 94 },
];

const Network: React.FC<{ wide: boolean }> = ({ wide }) => {
  const f = useCurrentFrame(); const { fps } = useVideoConfig();
  const W = wide ? 1130 : 912, H = wide ? 760 : 780;
  const cw = wide ? 470 : 500, ch = wide ? 196 : 200;
  const hub = { x: wide ? 300 : 175, y: H / 2 };
  const ys = [ch / 2 + 6, H / 2, H - ch / 2 - 6];
  const hubIn = spring({ frame: f - 6, fps, config: { damping: 12, mass: 0.7 } });
  const push = interpolate(f, [20, 175], [1, 1.05], { ...clamp, easing: Easing.inOut(Easing.cubic) });
  return (
    <Layout wide={wide} kicker="Load anywhere" lines={["From your network,", "not the internet."]}
      body="Every tool pulls from your archive. One alias gets each machine the model that fits it.">
      <div style={{ position: "relative", width: W, height: H, transform: `scale(${push})` }}>
        <svg width={W} height={H} style={{ position: "absolute", inset: 0, overflow: "visible" }}>
          {NODES.map((n, i) => {
            const x1 = hub.x + 120, y1 = hub.y, x2 = W - cw, y2 = ys[i], cx = (x1 + x2) / 2;
            const d = `M${x1},${y1} C${cx},${y1} ${cx},${y2} ${x2},${y2}`;
            const draw = interpolate(f, [14 + i * 4, 34 + i * 4], [0, 1], { ...clamp, easing: ease });
            const live = f < n.done;
            return (
              <g key={n.name}>
                <path d={d} fill="none" stroke={f >= n.done ? C.ok : "#c9c6bd"} strokeWidth={4} strokeLinecap="round"
                  pathLength={1} strokeDasharray="1" strokeDashoffset={1 - draw} />
                {live && draw >= 1 && [0, 1, 2, 3].map((j) => {
                  const t = ((f - 34 - i * 4) / 22 + j / 4) % 1;
                  const bx = (u: number, a: number, b: number, c: number, e: number) => (1 - u) ** 3 * a + 3 * (1 - u) ** 2 * u * b + 3 * (1 - u) * u * u * c + u ** 3 * e;
                  return <circle key={j} cx={bx(t, x1, cx, cx, x2)} cy={bx(t, y1, y1, y2, y2)} r={7} fill={RAIN[(i * 2 + j) % RAIN.length]} />;
                })}
              </g>
            );
          })}
        </svg>
        {/* the archive */}
        <div style={{ position: "absolute", left: hub.x - 140, top: hub.y - 150, width: 280, height: 300, borderRadius: 34, background: C.ink, color: "#fff",
          display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center", gap: 12, transform: `scale(${hubIn})`,
          boxShadow: `0 24px 60px rgba(20,20,18,.35), 0 0 0 ${6 + 4 * Math.sin(f / 6)}px rgba(255,255,255,.5)` }}>
          <Img src={staticFile("logo.svg")} style={{ width: 132, height: 132 }} />
          <div style={{ fontSize: 32, fontWeight: 800, letterSpacing: "-0.02em" }}>ModelLocker</div>
          <div style={{ fontFamily: MONO, fontSize: 19, color: "#a0a3a8" }}>on your server</div>
        </div>
        {NODES.map((n, i) => {
          const inn = spring({ frame: f - 8 - i * 5, fps, config: { damping: 13, mass: 0.7 } });
          const prog = interpolate(f, [34 + i * 4, n.done], [0, 1], { ...clamp, easing: Easing.inOut(Easing.quad) });
          const ok = spring({ frame: f - n.done, fps, config: { damping: 11 } });
          const done = f >= n.done;
          return (
            <div key={n.name} style={{ position: "absolute", left: W - cw, top: ys[i] - ch / 2, width: cw, height: ch, boxSizing: "border-box",
              background: C.surface, borderRadius: 20, padding: "20px 24px", border: `2px solid ${done ? C.ok : C.line}`,
              boxShadow: "0 16px 44px rgba(30,20,60,.14)", opacity: Math.min(1, inn * 2),
              transform: `translateX(${(1 - inn) * 200}px) scale(${done ? interpolate(f, [n.done, n.done + 4, n.done + 10], [1, 1.04, 1], clamp) : 1})` }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <div style={{ fontSize: 30, fontWeight: 800, letterSpacing: "-0.02em" }}>{n.name}</div>
                <div style={{ fontSize: 19, fontWeight: 700, background: "#efeee9", borderRadius: 999, padding: "5px 14px" }}>{n.client}</div>
              </div>
              <div style={{ fontSize: 25, fontWeight: 600, marginTop: 10 }}>{n.model}</div>
              {done
                ? <div style={{ fontSize: 21, fontWeight: 700, color: C.ok, marginTop: 10, transform: `scale(${0.8 + 0.2 * ok})`, transformOrigin: "left center" }}>✓ Loaded · {n.detail}</div>
                : <div style={{ height: 12, borderRadius: 6, background: "#efeee9", marginTop: 18, overflow: "hidden" }}>
                    <div style={{ height: "100%", width: `${prog * 100}%`, borderRadius: 6, background: `linear-gradient(90deg, ${RAIN.slice(3, 6).join(",")})` }} />
                  </div>}
            </div>
          );
        })}
      </div>
    </Layout>
  );
};

const End: React.FC<{ wide: boolean }> = ({ wide }) => {
  const f = useCurrentFrame();
  const pop = useSpring(3, { damping: 9, mass: 0.7, stiffness: 150 });
  const chips = ["Model manager", "Model server", "Archive", "Open source, one container"];
  const url = "github.com/spoisseroux/modellocker";
  return (
    <AbsoluteFill style={{ alignItems: "center", justifyContent: "center", flexDirection: "column", textAlign: "center", transform: `scale(${interpolate(f, [0, 90], [1.03, 1], clamp)})` }}>
      <div style={{ position: "relative" }}>
        <Ring at={6} size={150} />
        <div style={{ transform: `scale(${pop})` }}><Brand size={110} wink={70} /></div>
        <Burst at={6} x={70} y={55} n={16} reach={200} />
      </div>
      <div style={{ fontSize: wide ? 62 : 54, fontWeight: 800, letterSpacing: "-0.035em", marginTop: 40, lineHeight: 1.08 }}>
        <div><Words text="One place for every model." start={12} step={2} /></div>
        <div><Words text="Served to every machine." start={20} step={2} color={C.muted} /></div>
      </div>
      <div style={{ ...fadeUp(f, 30), display: "flex", gap: 12, marginTop: 36, flexWrap: "wrap", justifyContent: "center", maxWidth: 980 }}>
        {chips.map((c) => <div key={c} style={{ fontSize: 24, fontWeight: 600, color: C.ink, background: "rgba(255,255,255,.8)", border: `1px solid ${C.line}`,
          borderRadius: 999, padding: "9px 20px" }}>{c}</div>)}
      </div>
      <div style={{ ...fadeUp(f, 38), fontFamily: MONO, fontSize: 32, marginTop: 44, color: C.ink, position: "relative", paddingBottom: 10 }}>
        {url}
        <i style={{ position: "absolute", left: 0, bottom: 0, height: 5, borderRadius: 3, background: `linear-gradient(90deg, ${RAIN.join(",")})`,
          width: `${interpolate(f, [46, 66], [0, 100], { ...clamp, easing: ease })}%` }} />
      </div>
    </AbsoluteFill>
  );
};

export const Main: React.FC<{ wide: boolean }> = ({ wide }) => {
  const f = useCurrentFrame();
  const scenes: [number, number, React.FC<{ wide: boolean }>][] = [
    [S.title, S.hook, Title], [S.hook, S.lib, Hook], [S.lib, S.fit, Library], [S.fit, S.connect, Fit],
    [S.connect, S.end, Network], [S.end, TOTAL, End],
  ];
  return (
    <AbsoluteFill style={{ fontFamily: "Inter, sans-serif", color: C.ink, fontFeatureSettings: "'cv11'" }}>
      <Fonts />
      <Audio src={staticFile("soundtrack.wav")} />
      <Backdrop wide={wide} />
      {scenes.map(([from, to, Scene], i) => (
        <Sequence key={i} from={from} durationInFrames={to - from}><Scene wide={wide} /></Sequence>
      ))}
      {/* small brand mark on content scenes */}
      <Sequence from={S.lib} durationInFrames={S.end - S.lib}>
        <div style={{ position: "absolute", left: wide ? 90 : 84, top: wide ? 54 : 44 }}><Brand size={40} /></div>
      </Sequence>
      {CUTS.map((c) => <Wipe key={c} at={c} />)}
      {/* fade out at the very end */}
      <AbsoluteFill style={{ background: C.paper, opacity: interpolate(f, [TOTAL - 12, TOTAL], [0, 1], clamp), pointerEvents: "none" }} />
    </AbsoluteFill>
  );
};
