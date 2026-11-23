import React, { useEffect, useState } from 'react';
import { Link2, Link2Off, Loader2, Lock } from 'lucide-react';
import type { BlessingState } from './api';
import { BLESSING_ART } from './blessingArt';
import { CategoryChips, type ChipCategory } from './CategoryChips';
import { Pixel } from './ChallengePanel';
import { tf, useI18n } from './i18n';
import { useNotify } from './notify';

// BLESSINGS (backend tracker/blessings.py): permanent passives, each bound to
// one in-progress category and working only on its logs. Hours logged open
// them; binding and unbinding are free, but a blessing taken off rests a day
// before it can be bound again. A category holds one blessing, and a blessing
// sits on one category.

// Still sealed: the charm's shape on its dark plate, and no more.
const SILHOUETTE = 'brightness-0 invert opacity-[0.14]';

const fmt = (n: number) => n.toLocaleString('en-US');

/** How long an armed BIND / UNBIND waits for its second tap (as the shop's BUY). */
const CONFIRM_WINDOW_MS = 3000;

type Item = BlessingState['items'][number];

/** "3D 4H" / "5H" / "20M": how long something still rests. */
const restLeft = (ms: number) => {
  const mins = Math.max(0, Math.ceil(ms / 60_000));
  if (mins < 60) return `${mins}M`;
  const h = Math.ceil(mins / 60);
  return h >= 24 ? `${Math.floor(h / 24)}D${h % 24 ? ` ${h % 24}H` : ''}` : `${h}H`;
};

/** How many blessings there are, and so how many slots the rack holds. */
export const BLESSING_SLOTS = 8;

/** Every blessing as one fixed slot (4×2 on phones, 8×1 wider), so the rack
 *  is the same size with 0 or 8 bound: bound (its category's colour, its
 *  charm and [CODE]), open and unbound (dashed, a dim silhouette, "—"), or
 *  locked (a dim lock and the hours that open it). */
const BlessingRack: React.FC<{ items: Item[]; earned: number; borderCol: string; textMuted: string }> = ({ items, earned, borderCol, textMuted }) => {
  const { t } = useI18n();
  const bound = items.filter((b) => b.open && b.category).length;
  const slots: Array<Item | null> = Array.from({ length: BLESSING_SLOTS }, (_, i) => items[i] ?? null);
  return (
    <div className={`border p-2.5 space-y-2 ${bound ? 'border-amber-400/60 bg-amber-400/5' : borderCol}`}>
      <div className="flex items-baseline justify-between gap-2 h-4">
        <span className={`text-[9px] uppercase tracking-[0.14em] tabular-nums ${bound ? 'text-amber-400' : textMuted}`}>
          {tf(t.blessingRackBound, { n: bound, max: BLESSING_SLOTS })}
        </span>
        {earned > 0 && (
          <span className="text-[10px] font-bold tabular-nums text-amber-400" title={t.blessingEarned}>
            {tf(t.blessingRackEarned, { n: fmt(earned) })}
          </span>
        )}
      </div>
      <div className="grid grid-cols-4 sm:grid-cols-8 gap-1.5">
        {slots.map((b, i) => {
          if (!b) return <span key={`empty-${i}`} className={`h-16 border border-dashed opacity-40 ${borderCol}`} aria-hidden />;
          const art = BLESSING_ART[b.id];
          const cat = b.open ? b.category : null;
          if (cat) {
            return (
              <span
                key={b.id}
                className="h-16 min-w-0 border flex flex-col items-center justify-center gap-1"
                style={{ borderColor: cat.color, background: `${cat.color}1a` }}
                title={`${b.name} → [${cat.code}] ${cat.name}`}
              >
                <span className="w-8 h-8 flex items-center justify-center">{art && <Pixel art={art} className="w-8 h-8" />}</span>
                <span className="max-w-full truncate px-0.5 text-[9px] font-bold tracking-wider leading-none" style={{ color: cat.color }}>
                  [{cat.code}]
                </span>
              </span>
            );
          }
          return (
            <span
              key={b.id}
              className={`h-16 min-w-0 border flex flex-col items-center justify-center gap-1 ${borderCol} ${b.open ? 'border-dashed' : 'opacity-60'}`}
              title={b.open ? `${b.name} · ${t.blessingSlotOpen}` : `${b.name} · ${tf(t.blessingOpensAt, { n: fmt(b.hours) })}`}
            >
              <span className="w-8 h-8 flex items-center justify-center">
                {b.open ? (
                  art ? <Pixel art={art} className="w-8 h-8 opacity-30 grayscale" /> : <span className="w-1.5 h-1.5 bg-current opacity-30" />
                ) : (
                  <Lock className={`w-3.5 h-3.5 opacity-50 ${textMuted}`} />
                )}
              </span>
              <span className={`text-[9px] font-bold tracking-wider leading-none tabular-nums ${textMuted}`}>{b.open ? '—' : `${fmt(b.hours)}H`}</span>
            </span>
          );
        })}
      </div>
    </div>
  );
};

export const BlessingsPanel: React.FC<{
  blessings: BlessingState;
  /** In-progress categories: what a blessing can be bound to. */
  categories: ChipCategory[];
  /** For the cooldowns' countdown. */
  now: number;
  onBind: (id: string, category: number) => Promise<void>;
  onUnbind: (id: string) => Promise<void>;
  demo: boolean;
  borderCol: string;
  textMuted: string;
}> = ({ blessings, categories, now, onBind, onUnbind, demo, borderCol, textMuted }) => {
  const { t } = useI18n();
  const notify = useNotify();
  const [busy, setBusy] = useState<string | null>(null);
  // The category picked on each card, before BIND.
  const [picked, setPicked] = useState<Record<string, string>>({});
  // BIND and UNBIND ask twice (a wrong bind costs a day's rest to undo): the
  // first tap arms the button, and the arming lapses after a few seconds.
  const [armed, setArmed] = useState<string | null>(null);
  useEffect(() => {
    if (!armed) return;
    const id = window.setTimeout(() => setArmed(null), CONFIRM_WINDOW_MS);
    return () => window.clearTimeout(id);
  }, [armed]);
  const { hours, items } = blessings;
  const cooldownHours = blessings.cooldown_hours ?? 24;
  // Which category holds which blessing (only one each).
  const holder = new Map<string, Item>();
  for (const b of items) if (b.category) holder.set(String(b.category.id), b);

  const run = async (key: string, action: () => Promise<void>) => {
    setBusy(key);
    try {
      await action();
    } catch (err: unknown) {
      notify('error', t.notifyFailed, (err as Error).message || t.blessingFailed);
    } finally {
      setBusy(null);
      setArmed(null);
    }
  };

  const base = 'w-full h-8 border text-[10px] font-bold uppercase tracking-wider transition-colors';
  const off = `${base} ${borderCol} ${textMuted} opacity-60 cursor-not-allowed`;

  const controls = (b: Item) => {
    if (!b.open) {
      return (
        <>
          <div className="h-1 bg-current/10" aria-hidden>
            <div className="h-full bg-zinc-500" style={{ width: `${Math.min(100, (hours / b.hours) * 100)}%` }} />
          </div>
          <button type="button" disabled className={`${off} flex items-center justify-center gap-1.5`}>
            <Lock className="w-3 h-3" />
            {tf(t.blessingNeed, { a: fmt(Math.min(hours, b.hours)), b: fmt(b.hours) })}
          </button>
        </>
      );
    }
    if (b.category) {
      const key = `unbind:${b.id}`;
      const isArmed = armed === key;
      return (
        <button
          type="button"
          disabled={demo || busy !== null}
          onClick={() => (isArmed ? run(key, () => onUnbind(b.id)) : setArmed(key))}
          onBlur={() => setArmed((a) => (a === key ? null : a))}
          className={`${base} flex items-center justify-center gap-1.5 cursor-pointer disabled:cursor-not-allowed ${
            isArmed ? 'border-rose-400 bg-rose-400 text-zinc-950 hover:brightness-110' : 'border-amber-400/70 text-amber-400 hover:bg-amber-400/10'
          }`}
        >
          {busy === key ? (
            <Loader2 className="w-3.5 h-3.5 animate-spin" />
          ) : (
            <>
              <Link2Off className="w-3 h-3" />
              {isArmed ? tf(t.blessingUnbindConfirm, { t: restLeft(cooldownHours * 3_600_000) }) : t.blessingUnbind}
            </>
          )}
        </button>
      );
    }
    const rests = b.cooling_until ? Date.parse(b.cooling_until) - now : 0;
    if (rests > 0) {
      return (
        <button type="button" disabled className={off}>
          {tf(t.blessingResting, { t: restLeft(rests) })}
        </button>
      );
    }
    const free = categories.filter((c) => !holder.has(String(c.id)));
    if (!free.length) {
      return <div className={`text-[9px] uppercase tracking-wider ${textMuted}`}>{t.blessingNoFreeCategory}</div>;
    }
    // The pick, falling back to the first free category (derived, so a
    // category that was taken meanwhile never lingers).
    const target = free.find((c) => String(c.id) === picked[b.id]) ?? free[0];
    const key = `bind:${b.id}`;
    const isArmed = armed === key;
    return (
      <>
        <CategoryChips
          categories={free}
          selected={[String(target.id)]}
          onToggle={(id) => {
            setPicked((p) => ({ ...p, [b.id]: id }));
            // A new pick disarms: the confirm was for the old category.
            setArmed((a) => (a === key ? null : a));
          }}
          disabled={demo || busy !== null}
          borderCol={borderCol}
          textMuted={textMuted}
          caption={`[${target.code}] ${target.name}`}
        />
        <button
          type="button"
          disabled={demo || busy !== null}
          onClick={() => (isArmed ? run(key, () => onBind(b.id, Number(target.id))) : setArmed(key))}
          onBlur={() => setArmed((a) => (a === key ? null : a))}
          className={`${base} flex items-center justify-center gap-1.5 cursor-pointer hover:brightness-110 disabled:cursor-not-allowed disabled:opacity-60 ${
            isArmed ? 'border-emerald-400 bg-emerald-400 text-zinc-950 ring-1 ring-emerald-300/70' : 'border-amber-400 bg-amber-400 text-zinc-950'
          }`}
        >
          {busy === key ? (
            <Loader2 className="w-3.5 h-3.5 animate-spin" />
          ) : (
            <>
              <Link2 className="w-3 h-3" />
              {tf(isArmed ? t.blessingBindConfirm : t.blessingBindTo, { code: target.code })}
            </>
          )}
        </button>
      </>
    );
  };

  return (
    <section className="space-y-2" aria-label={t.blessingsTitle}>
      <BlessingRack items={items} earned={blessings.earned} borderCol={borderCol} textMuted={textMuted} />
      <div className="flex flex-wrap items-baseline justify-between gap-2 pt-1">
        <div className={`text-[10px] uppercase tracking-wider ${textMuted}`}>{t.blessingsTitle}</div>
        <div className={`text-[10px] uppercase tracking-wider tabular-nums ${textMuted}`}>{tf(t.blessingHoursLogged, { n: fmt(hours) })}</div>
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-2 @4xl:grid-cols-3 @6xl:grid-cols-4 gap-2">
        {items.map((b) => {
          const art = BLESSING_ART[b.id];
          const on = Boolean(b.open && b.category);
          return (
            <article
              key={b.id}
              className={`relative min-w-0 border p-3 flex flex-col gap-2 transition-colors ${
                on ? 'border-amber-400/70 bg-amber-400/5' : b.open ? 'border-amber-400/25' : borderCol
              }`}
            >
              {on && <span className="blessing-halo pointer-events-none absolute inset-0" aria-hidden />}
              <div className="flex items-start gap-3 min-w-0">
                <span
                  className={`shrink-0 w-14 h-14 flex items-center justify-center border bg-zinc-950 ${on ? 'border-amber-400' : borderCol}`}
                  style={on ? { background: 'radial-gradient(circle at 50% 55%, rgba(251,191,36,0.22), #09090b 70%)' } : undefined}
                  aria-hidden
                >
                  {art && <Pixel art={art} className={`w-10 h-10 ${!b.open ? SILHOUETTE : on ? 'charm-float' : 'opacity-70'}`} />}
                </span>
                <span className="min-w-0 flex-1">
                  <span className="flex items-start justify-between gap-2">
                    <span className="text-xs font-bold tracking-[0.12em] leading-tight break-words">{b.name}</span>
                    <span className={`shrink-0 text-[9px] uppercase tracking-wider tabular-nums ${textMuted}`}>{tf(t.blessingOpensAt, { n: fmt(b.hours) })}</span>
                  </span>
                  <span className={`block mt-1 text-[10px] font-bold leading-snug ${b.open ? 'text-amber-400' : textMuted}`}>{b.effect}</span>
                  {b.category && (
                    <span
                      className="inline-flex items-center gap-1 mt-1 px-1 border text-[9px] font-bold tracking-wider"
                      style={{ borderColor: b.category.color, color: b.category.color }}
                    >
                      <span className="w-1.5 h-1.5" style={{ background: b.category.color }} />
                      [{b.category.code}] {b.category.name}
                    </span>
                  )}
                </span>
              </div>
              {b.detail && <p className={`text-[10px] font-sans leading-relaxed ${textMuted}`}>{b.detail}</p>}
              <div className="mt-auto space-y-1.5">{controls(b)}</div>
            </article>
          );
        })}
      </div>
      <p className={`text-[10px] font-sans ${textMuted}`}>{tf(t.blessingHint, { h: cooldownHours })}</p>
    </section>
  );
};
