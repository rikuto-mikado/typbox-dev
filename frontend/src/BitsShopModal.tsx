import React, { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Bookmark, BookmarkCheck, Check, Home, Loader2, Zap, Lock, Play, Clock, Hourglass, ShieldCheck } from 'lucide-react';
import { api, type BitsActiveBuff, type BitsBuff, type BitsShopState, type CharmId, type RoomState, type StarterPack, type StarWish } from './api';
import { Glint, StarlightSky, StarWishes } from './StarlightSky';
import { BITS_PER_HOUR, studyTimeFor } from './bits';
import { BitShard, StudyTime } from './BitsBadge';
import { lookOf } from './buffArt';
import { BuffIcon } from './BuffIcon';
import { tf, useI18n } from './i18n';
import { thumbnail, TIER_LABEL, type FurnitureSpec } from './roomRender';
import { ChallengesTab } from './ChallengePanel';
import { PackSplash, StarterPacks } from './StarterPacks';
import { isDemo } from './demo';
import { CategoryChips } from './CategoryChips';
import { SegmentIndicator } from './SegmentIndicator';
import { TradeTab } from './TradeTab';
import { BlessingsPanel } from './Blessings';
import { AstraCharm, AstraIcon, CharmPicker } from './AstraCharm';
import { BankPanel } from './BankPanel';
import { useNotify } from './notify';
import { CHARM_ART } from './blessingArt';
import { Pixel } from './ChallengePanel';

// BITS // EXCHANGE, opened from the header balance (or MY ROOM): buffs and
// the furniture lineup. Catalogs, prices, the running buff and the
// lineup come from the server (economy.py / furniture.py); one buff runs at
// a time. BUY takes two taps (arm, then confirm) so a stray tap never spends.
// Each buff has a pixel icon and an accent colour (buffArt.ts).

const CONFIRM_WINDOW_MS = 3000;
const SPLASH_MS = 1700;
/** How long a MYSTERY CRATE rattles before it shows what it held. */
const CRATE_SHAKE_MS = 1000;
const BAR_CELLS = 20;

export type ShopTab = 'buffs' | 'furniture' | 'challenges' | 'trade' | 'bank';
/** The BUFFS tab's three views. */
type BuffsView = 'shop' | 'blessings' | 'starlight';

interface BitsShopModalProps {
  /** Bumped on every opening: the page switches to `initialTab` each time. */
  openSeq: number;
  /** Live balance (follows the logs instantly, like the header badge). */
  balance: number;
  /** Server state after a purchase, so the caller can sync `spent`. */
  onPurchased: (state: BitsShopState) => void;
  initialTab: ShopTab;
  /** The BOOSTS view to open on (the header loadout's sockets). */
  initialBoostsView?: BuffsView;
  onOpenRoom: () => void;
  isDark: boolean;
  borderCol: string;
  bgCard: string;
  textMuted: string;
  /** In-progress categories, for CATEGORY LOCK. */
  categories: Array<{ id: string | number; code: string; name: string; color: string }>;
}

type Splash =
  | { kind: 'buff'; itemId: string; name: string; crate?: boolean }
  | { kind: 'piece'; spec: FurnitureSpec };

// FALLING STAR's new pieces stay veiled in the FURNITURE tab until tapped:
// { piece id: when its group's lineup turns over (ISO) }. A veil ends when it
// is lifted, when that group's lineup changes on its own (daily, every 2 days,
// weekly), or when the piece is no longer on show, so a turnover never leaves
// a stray veil on the next lineup. Kept on this device.
const VEIL_KEY = 'typbox_shop_veils';
const GRANT_MS = 10_000;

const readVeils = (): Record<string, string> => {
  try {
    const raw = JSON.parse(localStorage.getItem(VEIL_KEY) ?? '{}');
    if (!raw || typeof raw !== 'object') return {};
    const now = Date.now();
    return Object.fromEntries(
      Object.entries(raw).filter(([, until]) => typeof until === 'string' && Date.parse(until) > now)
    ) as Record<string, string>;
  } catch {
    return {};
  }
};

const writeVeils = (veils: Record<string, string>) => {
  try {
    localStorage.setItem(VEIL_KEY, JSON.stringify(veils));
  } catch {
    // Storage can be off: the veils still work for this visit.
  }
};

const formatLeft = (ms: number): string => {
  const mins = Math.max(0, Math.round(ms / 60000));
  const h = Math.floor(mins / 60);
  const m = mins % 60;
  if (h >= 48) return `${Math.floor(h / 24)}D ${h % 24}H`;
  return h > 0 ? `${h}H ${String(m).padStart(2, '0')}M` : `${m}M`;
};

const fmt = (n: number) => n.toLocaleString('en-US');

/** Retro segmented meter: BAR_CELLS blocks, the filled ones in the accent. */
const CellBar: React.FC<{ pct: number; accent: string; borderCol: string }> = ({ pct, accent, borderCol }) => {
  const lit = Math.ceil((Math.max(0, Math.min(100, pct)) / 100) * BAR_CELLS);
  return (
    <div className={`flex gap-0.5 p-0.5 border ${borderCol}`} aria-hidden>
      {Array.from({ length: BAR_CELLS }, (_, i) => (
        <span
          key={i}
          className="h-2 flex-1 transition-colors duration-500"
          style={{ background: i < lit ? accent : 'rgba(127, 127, 127, 0.15)' }}
        />
      ))}
    </div>
  );
};

/** IRON CONTRACT: one cell per contract day, filled toward its goal. */
const ContractDays: React.FC<{
  contract: NonNullable<BitsActiveBuff['contract']>;
  accent: string;
  borderCol: string;
  textMuted: string;
}> = ({ contract, accent, borderCol, textMuted }) => {
  const { t } = useI18n();
  const goal = contract.min_minutes;
  return (
    <div className="grid gap-1" style={{ gridTemplateColumns: `repeat(${contract.days.length}, minmax(0, 1fr))` }}>
      {contract.days.map((d, i) => {
        const pct = Math.min(100, (d.minutes / goal) * 100);
        const fill = d.state === 'failed' ? '#f43f5e' : d.state === 'done' ? '#34d399' : accent;
        return (
          <div
            key={d.date}
            className={`p-1 border ${d.state === 'live' ? '' : borderCol} min-w-0`}
            style={d.state === 'live' ? { borderColor: accent } : undefined}
            title={tf(t.bitsContractDayTitle, { date: d.date, h: (d.minutes / 60).toFixed(1), goal: goal / 60 })}
          >
            <div className="flex items-center justify-between gap-1 text-[8px] uppercase tracking-wider">
              <span className={d.state === 'pending' ? textMuted : 'font-bold'}>{tf(t.bitsContractDay, { n: i + 1 })}</span>
              <span className="tabular-nums" style={{ color: d.state === 'pending' ? undefined : fill }}>
                {d.covered ? '✦' : d.state === 'done' ? '✓' : d.state === 'failed' ? '✕' : `${(d.minutes / 60).toFixed(1)}h`}
              </span>
            </div>
            <div className="mt-1 h-1.5 bg-zinc-500/15">
              <div className="h-full transition-[width] duration-500" style={{ width: `${pct}%`, background: fill }} />
            </div>
          </div>
        );
      })}
    </div>
  );
};

const ActiveBuffCard: React.FC<{
  buff: BitsActiveBuff;
  guardOn: boolean;
  isDark: boolean;
  borderCol: string;
  textMuted: string;
  /** Cancels the buff (two taps: arm, then confirm, like BUY). */
  onCancel: () => Promise<void>;
}> = ({ buff, guardOn, isDark, borderCol, textMuted, onCancel }) => {
  const { t } = useI18n();
  const [armed, setArmed] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  useEffect(() => {
    if (!armed) return;
    const id = window.setTimeout(() => setArmed(false), CONFIRM_WINDOW_MS);
    return () => window.clearTimeout(id);
  }, [armed]);
  const refund = buff.refund ?? 0;
  const handleCancel = async () => {
    if (!armed) {
      setArmed(true);
      return;
    }
    setArmed(false);
    setCancelling(true);
    try {
      await onCancel();
    } finally {
      setCancelling(false);
    }
  };
  // Ticks the countdown; read in an effect-driven state, not during render.
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => setNow(Date.now()), 30_000);
    return () => window.clearInterval(id);
  }, []);
  const look = lookOf(buff.item_id);
  const ink = isDark ? look.accent : look.ink;
  const contract = buff.contract ?? null;
  const byMinutes = buff.total_minutes !== null && buff.remaining_minutes !== null;
  const total = byMinutes ? buff.total_minutes! : buff.total_uses ?? 1;
  const left = byMinutes ? buff.remaining_minutes! : buff.remaining_uses ?? 0;
  const pct = (left / total) * 100;
  return (
    <div
      className="p-3 border flex flex-col gap-2.5"
      style={{ borderColor: look.accent, background: look.tint, ['--buff-accent' as string]: look.accent }}
    >
      <div className="flex gap-3 items-center">
      <div className="buff-live-ring shrink-0 w-14 h-14 flex items-center justify-center" style={{ background: look.tint }}>
        <BuffIcon itemId={buff.item_id} className="w-10 h-10" />
      </div>
      <div className="min-w-0 flex-1 space-y-1.5">
        <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-0.5">
          <span className="flex items-center gap-1.5 font-bold tracking-wider" style={{ color: ink }}>
            <Zap className="w-3.5 h-3.5" />
            {buff.name}
          </span>
          <span className={`text-[10px] tabular-nums ${textMuted}`}>
            {tf(t.bitsExpiresIn, { t: formatLeft(new Date(buff.expires_at).getTime() - now) })}
          </span>
        </div>
        {buff.guardable && (buff.guarded || guardOn) && (
          <div className={`flex items-center gap-1 text-[9px] font-bold uppercase tracking-wider ${buff.guarded ? textMuted : 'text-amber-400'}`}>
            <Glint className="w-2.5 h-2.5" />
            {buff.guarded ? t.starlightBuffUsed : t.starlightBuffOn}
          </div>
        )}
        {contract ? (
          <ContractDays contract={contract} accent={look.accent} borderCol={borderCol} textMuted={textMuted} />
        ) : (
          <CellBar pct={pct} accent={look.accent} borderCol={borderCol} />
        )}
        {(buff.category || buff.via) && (
          <div className="flex flex-wrap items-center gap-1.5 text-[9px] uppercase tracking-wider">
            {buff.category && (
              <span className={`flex items-center gap-1 px-1.5 py-0.5 border ${borderCol}`}>
                <span className={textMuted}>{t.bitsLockedTo}</span>
                <span className="w-1.5 h-1.5 rounded-full" style={{ background: buff.category.color }} />
                <span className="font-bold">[{buff.category.code}]</span>
              </span>
            )}
            {buff.via && (
              <span className={`flex items-center gap-1 px-1.5 py-0.5 border ${borderCol} ${textMuted}`}>
                <BuffIcon itemId={buff.via} className="w-3 h-3" />
                {t.bitsFromCrate}
              </span>
            )}
          </div>
        )}
        {buff.status && (
          <div className="text-[9px] uppercase tracking-wider font-bold tabular-nums" style={{ color: ink }}>
            {buff.status}
          </div>
        )}
        <div className="flex flex-wrap items-center justify-between gap-2 text-[10px]">
          <span className={`tabular-nums ${textMuted}`}>
            {contract
              ? contract.days.every((d) => d.state === 'pending')
                ? t.bitsContractStarts
                : tf(t.bitsContractPayout, { n: fmt(contract.payout), d: contract.days.length })
              : buff.rate_now != null
              ? `${tf(t.bitsMinutesLeft, { a: left, b: total })} · ${tf(t.bitsLunarRate, { n: buff.rate_now })}`
              : byMinutes
              ? tf(t.bitsMinutesLeft, { a: left, b: total })
              : tf(t.bitsUsesLeft, { a: left, b: total })}
          </span>
          <span className="font-bold tabular-nums" style={{ color: ink }}>
            {contract && buff.bonus_earned === 0
              ? tf(t.bitsContractStake, { n: fmt(contract.payout / contract.multiplier) })
              : tf(t.bitsBonusEarned, { n: fmt(buff.bonus_earned) })}
          </span>
        </div>
      </div>
      </div>
      {buff.refund !== undefined && (
        <div className={`flex flex-wrap items-center justify-between gap-2 pt-2 border-t ${borderCol}`}>
          <span className={`text-[9px] font-sans leading-relaxed max-w-[44ch] ${textMuted}`}>
            {contract ? t.bitsContractCancelHint : tf(t.bitsCancelHint, { n: fmt(refund) })}
          </span>
          <button
            type="button"
            onClick={handleCancel}
            disabled={cancelling}
            className={`shrink-0 px-2.5 py-1 border text-[10px] font-bold uppercase tracking-wider cursor-pointer transition-colors disabled:opacity-50 ${
              armed ? 'border-rose-500 bg-rose-500 text-zinc-950' : 'border-rose-500/50 text-rose-400 hover:bg-rose-500/10'
            }`}
          >
            {cancelling ? (
              <Loader2 className="w-3.5 h-3.5 animate-spin mx-auto" />
            ) : armed ? (
              contract ? t.bitsContractForfeit : tf(t.bitsCancelConfirm, { n: fmt(refund) })
            ) : (
              t.bitsCancelBuff
            )}
          </button>
        </div>
      )}
    </div>
  );
};

/** A rest of days reads as days: 7 DAYS, not 168H. */
const restLength = (hours: number) => (hours > 48 ? `${hours / 24} DAYS` : `${hours}H`);

/** When this buff would start paying if bought right now. */
const BuffStart: React.FC<{ timing: NonNullable<BitsBuff['timing']>; borderCol: string; textMuted: string }> = ({
  timing,
  borderCol,
  textMuted,
}) => {
  const { t } = useI18n();
  const look = {
    now: { Icon: Play, ink: 'text-emerald-500' },
    later: { Icon: Clock, ink: 'text-amber-500' },
    waiting: { Icon: Hourglass, ink: 'text-sky-500' },
  }[timing.state];
  const until = timing.ends_at
    ? new Date(timing.ends_at)
        .toLocaleString('en-US', { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false })
        .replace(',', '')
        .replace(' 24:', ' 00:')
    : null;
  return (
    <div className={`px-1.5 py-1 border ${borderCol} space-y-0.5`}>
      <div className="flex items-baseline justify-between gap-x-2 text-[10px] font-bold uppercase tracking-wider">
        <span className={`min-w-0 flex items-center gap-1 ${look.ink}`}>
          <look.Icon className="w-3 h-3 shrink-0 self-center" aria-hidden />
          <span className={`font-normal text-[8px] ${textMuted}`}>{t.bitsStartsLabel}</span>
          {timing.starts}
        </span>
        {until && (
          <span className={`shrink-0 whitespace-nowrap text-[8px] font-normal tabular-nums ${textMuted}`}>
            {tf(t.bitsUntil, { t: until })}
          </span>
        )}
      </div>
      <p className={`m-0 text-[9px] font-sans leading-snug ${textMuted}`}>{timing.note}</p>
    </div>
  );
};

/** LASTS / COVERS / BEST CASE chips; empty against an older server. */
const buffStats = (buff: BitsBuff, t: ReturnType<typeof useI18n>['t']): Array<[string, string]> => {
  if (buff.expires === undefined || buff.odds) return [];
  if (buff.contract) {
    return [
      [t.bitsStatLasts, tf(t.bitsStatDays, { n: buff.contract.days })],
      [t.bitsStatCovers, tf(t.bitsStatPerDay, { h: buff.contract.min_minutes / 60 })],
      [t.bitsStatBest, buff.max_bonus ? `+${fmt(buff.max_bonus)}` : '—'],
    ];
  }
  const lasts =
    buff.expires === 'mornings'
      ? tf(t.bitsStatMornings, { n: buff.mornings ?? 0 })
      : buff.expires === 'weekend'
      ? t.bitsStatWeekend
      : (buff.hours ?? 0) >= 120 && (buff.hours ?? 0) % 24 === 0
      ? tf(t.bitsStatDays, { n: (buff.hours ?? 0) / 24 })
      : tf(t.bitsStatHours, { n: buff.hours ?? 0 });
  const covers = buff.minutes
    ? tf(t.bitsStatHours, { n: Math.round(buff.minutes / 60) })
    : tf(t.bitsStatLogs, { n: buff.uses ?? 0 });
  const best = buff.max_bonus ? `+${fmt(buff.max_bonus)}` : t.bitsStatLuck;
  return [
    [t.bitsStatLasts, lasts],
    [t.bitsStatCovers, covers],
    [t.bitsStatBest, best],
  ];
};

export const BitsShopModal: React.FC<BitsShopModalProps> = ({
  openSeq,
  balance,
  onPurchased,
  initialTab,
  initialBoostsView = 'shop',
  onOpenRoom,
  isDark,
  borderCol,
  bgCard,
  textMuted,
  categories,
}) => {
  const { t } = useI18n();
  const notify = useNotify();
  const [tab, setTab] = useState<ShopTab>(initialTab);
  const [buffsView, setBuffsView] = useState<BuffsView>(initialBoostsView);
  // FALLING STAR: until when the "go to FURNITURE" card shows, and the pieces
  // the wish dealt in, veiled until tapped (see VEIL_KEY).
  const [granted, setGranted] = useState<number | null>(null);
  const [grantedUse, setGrantedUse] = useState<StarWish | null>(null);
  const [veils, setVeils] = useState<Record<string, string>>(readVeils);
  const [lifting, setLifting] = useState<string | null>(null);
  const [state, setState] = useState<BitsShopState | null>(null);
  const [wishArmed, setWishArmed] = useState<string | null>(null);
  const [room, setRoom] = useState<RoomState | null>(null);
  const [packSplash, setPackSplash] = useState<StarterPack | null>(null);
  const [packPulse, setPackPulse] = useState(false);
  const packSection = useRef<HTMLElement>(null);
  const pulseTimer = useRef<number | null>(null);
  const [now, setNow] = useState(() => Date.now());
  // Each opening starts on the tab the caller asked for, also when the page
  // is already up (derived during render rather than in an effect).
  const [seenSeq, setSeenSeq] = useState(openSeq);
  if (seenSeq !== openSeq) {
    setSeenSeq(openSeq);
    setTab(initialTab);
    setBuffsView(initialBoostsView);
  }
  const [loadError, setLoadError] = useState<string | null>(null);
  const [cancelNotice, setCancelNotice] = useState<string | null>(null);
  const [armed, setArmed] = useState<string | null>(null);
  const [buying, setBuying] = useState<string | null>(null);
  const [splash, setSplash] = useState<Splash | null>(null);
  const [crateOpen, setCrateOpen] = useState(false);
  const [lockCategory, setLockCategory] = useState<string>('');
  // HYDRA's heads as picked in the CHALLENGES tab (null = the suggestion).
  const [hydraPick, setHydraPick] = useState<string[] | null>(null);
  // Furniture reserve: the piece a request is in flight for, and the one
  // armed for a second tap (replacing a hold that has left the lineup).
  const [reserving, setReserving] = useState<string | null>(null);
  const [reserveArmed, setReserveArmed] = useState<string | null>(null);
  const armTimer = useRef<number | null>(null);
  const reserveTimer = useRef<number | null>(null);
  const splashTimers = useRef<number[]>([]);

  useEffect(() => {
    let cancelled = false;
    api.room
      .get()
      .then((r) => {
        if (cancelled) return;
        setRoom(r);
        setNow(Date.now());
      })
      .catch((err: Error) => !cancelled && setLoadError(err.message || t.bitsLoadFailed));
    api.bits
      .get()
      .then((s) => {
        if (!cancelled) {
          setState(s);
          setLoadError(null);
        }
      })
      .catch((err: Error) => {
        if (!cancelled) setLoadError(err.message || t.bitsLoadFailed);
      });
    return () => {
      cancelled = true;
    };
  }, [t.bitsLoadFailed]);

  useEffect(
    () => () => {
      if (armTimer.current !== null) window.clearTimeout(armTimer.current);
      if (reserveTimer.current !== null) window.clearTimeout(reserveTimer.current);
      splashTimers.current.forEach((id) => window.clearTimeout(id));
    },
    []
  );

  // Keeps the lineup countdowns moving while the shop is open, and fetches
  // the next lineup as soon as one of its groups turns over.
  const lineupResetsAt = room?.weekly.resets_at;
  // The crate changes on a clock: fetch the new one if the shop is left open.
  const crateTurnsAtRaw = state?.starlight?.crate_turns_at;
  const crateHasTurned = Boolean(crateTurnsAtRaw) && now >= new Date(crateTurnsAtRaw as string).getTime();
  useEffect(() => {
    if (!crateHasTurned) return;
    api.bits.get().then(setState).catch(() => {});
  }, [crateHasTurned]);

  useEffect(() => {
    const tick = window.setInterval(() => setNow(Date.now()), 30_000);
    let turnover: number | undefined;
    if (lineupResetsAt) {
      const ms = new Date(lineupResetsAt).getTime() - Date.now();
      turnover = window.setTimeout(() => {
        api.room
          .get()
          .then((r) => {
            setRoom(r);
            setNow(Date.now());
          })
          .catch(() => {});
      }, Math.min(Math.max(1_000, ms + 1_000), 2_000_000_000));
    }
    return () => {
      window.clearInterval(tick);
      if (turnover !== undefined) window.clearTimeout(turnover);
    };
  }, [lineupResetsAt]);

  const busy = Boolean(state?.active_buff);
  const furnitureById = new Map((room?.catalog ?? []).map((f) => [f.id, f]));

  // The chosen CATEGORY LOCK target, falling back to the first category
  // (derived, so a deleted pick never lingers).
  const lockTarget = categories.find((c) => String(c.id) === lockCategory) ?? categories[0];

  const showSplash = (next: Splash, sticky: boolean) => {
    splashTimers.current.forEach((id) => window.clearTimeout(id));
    splashTimers.current = [];
    setSplash(next);
    const crate = next.kind === 'buff' && next.crate;
    setCrateOpen(!crate);
    if (crate) splashTimers.current.push(window.setTimeout(() => setCrateOpen(true), CRATE_SHAKE_MS));
    // A new piece waits for PLACE IT / a tap; a buff splash fades by itself.
    if (!sticky) {
      splashTimers.current.push(
        window.setTimeout(() => setSplash(null), SPLASH_MS + (crate ? CRATE_SHAKE_MS : 0))
      );
    }
  };
  const closeSplash = () => {
    splashTimers.current.forEach((id) => window.clearTimeout(id));
    splashTimers.current = [];
    setSplash(null);
  };

  const handleCancelBuff = async () => {
    try {
      const next = await api.bits.cancel();
      setState(next);
      onPurchased(next);
      setCancelNotice(tf(t.bitsCancelled, { n: fmt(next.refunded) }));
    } catch (err: unknown) {
      notify('error', t.notifyFailed, (err as Error).message || t.bitsCancelFailed);
    }
  };

  const handleWishPiece = async (itemId: string) => {
    if (wishArmed !== itemId) {
      setWishArmed(itemId);
      window.setTimeout(() => setWishArmed((cur) => (cur === itemId ? null : cur)), CONFIRM_WINDOW_MS);
      return;
    }
    setWishArmed(null);
    try {
      const next = await api.bits.starlight('festival', itemId);
      setState(next);
      onPurchased(next);
      setRoom(await api.room.get());
    } catch (err: unknown) {
      notify('error', t.notifyFailed, (err as Error).message || t.starWishFailed);
    }
  };
  const wearCharm = async (id: CharmId | null) => {
    const next = await api.bits.wearCharm(id);
    setState(next);
    onPurchased(next);
  };

  const handleWish = async (use: StarWish) => {
    const before = room?.weekly;
    try {
      const next = await api.bits.starlight(use);
      setState(next);
      onPurchased(next);
      if (use !== 'reroll' && use !== 'scatter') return;
      const fresh = await api.room.get();
      setRoom(fresh);
      // Veil what the wish dealt in: each new piece until its group turns over.
      const dealt: Record<string, string> = {};
      for (const group of fresh.weekly.groups ?? []) {
        if (group.every_days === 0) continue;
        const was = new Set(before?.groups?.find((g) => g.tier === group.tier && g.every_days === group.every_days)?.items ?? []);
        for (const id of group.items) if (!was.has(id)) dealt[id] = group.resets_at;
      }
      const onShow = new Set(fresh.weekly.items);
      setVeils((prev) => {
        const kept = Object.fromEntries(Object.entries(prev).filter(([id, until]) => onShow.has(id) && Date.parse(until) > Date.now()));
        const merged = { ...kept, ...dealt };
        writeVeils(merged);
        return merged;
      });
      setGranted(Date.now() + GRANT_MS);
      setGrantedUse(use);
    } catch (err: unknown) {
      notify('error', t.notifyFailed, (err as Error).message || t.starWishFailed);
    }
  };

  // The "go to FURNITURE" card shows for GRANT_MS after the wish.
  useEffect(() => {
    if (granted === null) return;
    const id = window.setTimeout(() => setGranted(null), Math.max(0, granted - Date.now()));
    return () => window.clearTimeout(id);
  }, [granted]);

  const goToNewLineup = () => {
    setGranted(null);
    setTab('furniture');
    window.scrollTo({ top: 0 });
  };

  /** Lifts a veil: a short reveal, then the piece is shown for good. */
  const liftVeil = (id: string) => {
    setLifting(id);
    window.setTimeout(() => {
      setVeils((prev) => {
        const next = { ...prev };
        delete next[id];
        writeVeils(next);
        return next;
      });
      setLifting((cur) => (cur === id ? null : cur));
    }, 420);
  };

  const handleForfeitChallenge = async () => {
    try {
      const next = await api.bits.forfeitChallenge();
      setState(next);
      onPurchased(next);
    } catch (err: unknown) {
      notify('error', t.notifyFailed, (err as Error).message || t.chForfeitFailed);
    }
  };

  const handleBuy = async (itemId: string) => {
    setCancelNotice(null);
    if (armed !== itemId) {
      setArmed(itemId);
      if (armTimer.current !== null) window.clearTimeout(armTimer.current);
      armTimer.current = window.setTimeout(() => setArmed(null), CONFIRM_WINDOW_MS);
      return;
    }
    setArmed(null);
    setBuying(itemId);
    try {
      const offer = state?.buffs.find((b) => b.item_id === itemId);
      const hydra = state?.challenges?.raids.find((r) => r.item_id === itemId && r.heads);
      const next = await api.bits.buy(
        itemId,
        offer?.needs_category ? lockTarget?.id : undefined,
        hydra ? hydraPick ?? (hydra.suggested ?? []).map(String) : undefined
      );
      setState(next);
      onPurchased(next);
      const piece = furnitureById.get(itemId);
      if (itemId.startsWith('raid_') || itemId.startsWith('rival_')) {
        // A challenge shows up as the running card at the top of its tab.
      } else if (itemId.startsWith('pack_')) {
        const pack = room?.starter_packs?.find((p) => p.id === itemId);
        setRoom(await api.room.get());
        if (pack) setPackSplash(pack);
      } else if (piece) {
        setRoom(await api.room.get());
        showSplash({ kind: 'piece', spec: piece }, true);
      } else {
        // A crate starts the buff it rolled: show that one.
        const running = next.active_buff;
        showSplash(
          {
            kind: 'buff',
            itemId: running?.item_id ?? itemId,
            name: running?.name ?? offer?.name ?? itemId,
            crate: Boolean(offer?.odds),
          },
          false
        );
      }
    } catch (err: unknown) {
      notify('error', t.notifyFailed, (err as Error).message || t.bitsBuyFailed);
    } finally {
      setBuying(null);
    }
  };

  const lineup = room?.weekly ?? null;
  const reserve = lineup?.reserve ?? null;
  const reserveGone = Boolean(reserve && lineup && !lineup.items.includes(reserve));
  // One section per turnover rate (weekly, every 2 days, daily); an older
  // server without groups shows its single lineup.
  const eventGroup = lineup?.groups?.find((g) => g.every_days === 0);
  const shopSections: Array<{ every: number; items: string[]; resetsAt: string }> = !lineup
    ? []
    : lineup.groups?.length
    ? [0, 7, 2, 1]
        .map((every) => lineup.groups!.filter((g) => g.every_days === every))
        .filter((groups) => groups.length > 0)
        .map((groups) => ({
          every: groups[0].every_days,
          items: groups.flatMap((g) => g.items),
          resetsAt: groups[0].resets_at,
        }))
    : [{ every: 0, items: lineup.items, resetsAt: lineup.resets_at }];
  const everyLabel = (every: number) =>
    every === 0 && eventGroup?.event
      ? tf(t.bitsEventHeading, { name: eventGroup.event.name })
      : every === 1
      ? t.bitsShopEvery1
      : every === 2
      ? t.bitsShopEvery2
      : t.bitsShopEvery7;

  const handleReserve = async (itemId: string | null) => {
    setCancelNotice(null);
    // Taking a new piece drops a hold that has already left the lineup for
    // good (until it comes round again): ask for a second tap first.
    if (itemId && reserveGone && reserveArmed !== itemId) {
      setReserveArmed(itemId);
      if (reserveTimer.current !== null) window.clearTimeout(reserveTimer.current);
      reserveTimer.current = window.setTimeout(() => setReserveArmed(null), CONFIRM_WINDOW_MS);
      return;
    }
    setReserveArmed(null);
    setReserving(itemId ?? reserve);
    try {
      setRoom(await api.room.reserve(itemId));
    } catch (err: unknown) {
      notify('error', t.notifyFailed, (err as Error).message || t.bitsReserveFailed);
    } finally {
      setReserving(null);
    }
  };

  const reserveButton = (itemId: string) => {
    const held = reserve === itemId;
    const isArmed = reserveArmed === itemId;
    return (
      <button
        type="button"
        onClick={() => handleReserve(held ? null : itemId)}
        disabled={reserving !== null}
        title={held ? undefined : t.bitsReserveTitle}
        aria-pressed={held}
        className={`py-1 border text-[9px] font-bold uppercase tracking-wider flex items-center justify-center gap-1 transition-colors ${
          reserving !== null ? 'opacity-50 cursor-not-allowed' : 'cursor-pointer'
        } ${
          held
            ? 'border-sky-500/70 text-sky-400 hover:border-rose-500/60 hover:text-rose-400'
            : isArmed
            ? 'border-sky-500 bg-sky-500 text-zinc-950'
            : `${borderCol} ${textMuted} hover:text-sky-400 hover:border-sky-500/60`
        }`}
      >
        {reserving === itemId ? (
          <Loader2 className="w-3 h-3 animate-spin" />
        ) : held ? (
          <BookmarkCheck className="w-3 h-3" />
        ) : (
          <Bookmark className="w-3 h-3" />
        )}
        {held ? t.bitsUnreserve : isArmed ? t.bitsReserveReplace : t.bitsReserve}
      </button>
    );
  };

  // Each buff cools down on its own timer; the others stay on sale meanwhile.
  // The crate on the shelf, while what the stars saw in it still holds.
  const crateTurnsAt = state?.starlight?.crate_turns_at ? new Date(state.starlight.crate_turns_at).getTime() : 0;
  const omenBuff =
    state?.starlight?.omen_id && now < crateTurnsAt
      ? state.buffs.find((b) => b.item_id === state.starlight?.omen_id) ?? null
      : null;
  const cooldownLeft = (itemId: string) => {
    const until = state?.buff_cooldowns?.[itemId];
    return until ? new Date(until).getTime() - now : 0;
  };

  const buyButton = (itemId: string, price: number, blockedLabel: string | null, accent = '#fbbf24') => {
    const short = balance < price;
    const isArmed = armed === itemId;
    const disabled = isDemo() || Boolean(blockedLabel) || buying !== null;
    // Short of BITS: it looks off but still answers a tap, with a toast
    // saying how far off (a dead button explains nothing).
    const dim = disabled || short;
    return (
      <button
        type="button"
        onClick={() =>
          short
            ? notify('error', t.notifyShort, tf(t.notifyShortBody, { n: fmt(price - balance), h: studyTimeFor(price - balance) }))
            : handleBuy(itemId)
        }
        disabled={disabled}
        aria-disabled={dim}
        className={`mt-auto py-1.5 border text-[10px] font-bold uppercase tracking-wider transition-colors ${
          dim ? `${borderCol} ${textMuted} opacity-50 ${disabled ? 'cursor-not-allowed' : 'cursor-pointer'}` : 'cursor-pointer hover:brightness-110'
        }`}
        style={
          dim
            ? undefined
            : isArmed
            ? { borderColor: accent, background: accent, color: '#09090b' }
            : { borderColor: accent, color: isDark ? accent : undefined }
        }
      >
        {buying === itemId ? (
          <Loader2 className="w-3.5 h-3.5 animate-spin mx-auto" />
        ) : blockedLabel ? (
          blockedLabel
        ) : short ? (
          tf(t.bitsNeedMore, { n: fmt(price - balance) })
        ) : isArmed ? (
          tf(t.bitsConfirm, { n: fmt(price) })
        ) : (
          t.bitsBuy
        )}
      </button>
    );
  };

  /** One furniture card: its sprite on a little stage, price, BUY and RESERVE. */
  const locked = Boolean(room?.starter_required);
  // A locked piece points back to what opens it.
  const showPacks = () => {
    packSection.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    setPackPulse(false);
    window.requestAnimationFrame(() => setPackPulse(true));
    if (pulseTimer.current !== null) window.clearTimeout(pulseTimer.current);
    pulseTimer.current = window.setTimeout(() => setPackPulse(false), 1400);
  };
  const renderPiece = (id: string) => {
    const spec = furnitureById.get(id);
    if (!spec || !room) return null;
    const owned = room.inventory[id] ?? 0;
    const featured = spec.tier === 4;
    const held = reserve === id;
    // Integer zoom keeps the sprite's pixels square.
    const zoom = Math.max(1, Math.min(4, Math.floor(72 / (Math.max(spec.w, spec.h) * 8))));
    // Dealt in by a FALLING STAR and not looked at yet.
    const veiled = Boolean(veils[id]) && Date.parse(veils[id]) > now && Boolean(room.weekly.items.includes(id));
    return (
      <div
        key={id}
        className={`relative p-2 border flex flex-col gap-1.5 ${
          held ? 'border-sky-500/70' : featured ? 'border-amber-500/70 shop-featured' : borderCol
        }`}
      >
        {veiled && (
          <button
            type="button"
            onClick={() => liftVeil(id)}
            className={`shop-veil absolute inset-0 z-10 flex flex-col items-center justify-center gap-1.5 cursor-pointer ${lifting === id ? 'shop-veil-lift' : ''}`}
            aria-label={t.veilReveal}
          >
            <span className="shop-veil-mark text-3xl font-bold leading-none">?</span>
            <span className="text-[9px] font-bold uppercase tracking-[0.25em] text-indigo-100">{t.veilNew}</span>
            <span className="text-[9px] uppercase tracking-wider text-indigo-200/70">{t.veilTap}</span>
          </button>
        )}
        {/* A little stage: back wall, floor line, the piece standing on it. */}
        <div
          className={`relative h-24 flex items-end justify-center border ${borderCol} overflow-hidden`}
          style={{
            background: isDark
              ? 'linear-gradient(#232327 0 72%, #1a1a1d 72%)'
              : 'linear-gradient(#f4f4f5 0 72%, #e4e4e7 72%)',
          }}
        >
          <img
            src={thumbnail(spec)}
            alt=""
            className={`relative mb-[7%] ${owned > 0 ? 'opacity-45' : locked ? 'opacity-40 grayscale' : ''}`}
            style={{ imageRendering: 'pixelated', width: spec.w * 8 * zoom, height: spec.h * 8 * zoom }}
          />
          {owned > 0 && (
            <span className="absolute top-1.5 right-1.5 flex items-center gap-1 px-1.5 py-0.5 bg-emerald-500 text-zinc-950 text-[9px] font-bold -rotate-6">
              <Check className="w-3 h-3" />
              {t.bitsOwned}
            </span>
          )}
          {locked && (
            <span className="absolute top-1.5 right-1.5 p-1 bg-zinc-900 text-amber-400" aria-hidden>
              <Lock className="w-3 h-3" />
            </span>
          )}
          {held && owned === 0 && (
            <span className="absolute top-1.5 left-1.5 flex items-center gap-1 px-1.5 py-0.5 bg-sky-500 text-zinc-950 text-[9px] font-bold">
              <BookmarkCheck className="w-3 h-3" />
              {t.bitsReserved}
            </span>
          )}
        </div>
        <div className="min-w-0">
          <div className="text-[10px] font-bold truncate">{spec.name}</div>
          <div className={`text-[9px] ${featured ? 'text-amber-400 font-bold' : textMuted}`}>
            {TIER_LABEL[spec.tier]} · {spec.w}×{spec.h}
          </div>
        </div>
        <div className="flex flex-wrap items-baseline gap-x-1 tabular-nums text-[11px]">
          <span className="flex items-center gap-1 font-bold self-center">
            <BitShard className="w-2.5 h-2.5" />
            {fmt(spec.price)}
          </span>
          <StudyTime bits={spec.price} className={textMuted} />
        </div>
        {/* One of each piece: owned ones (a starter pack's too) read OWNED and can't be bought again. */}
        {locked ? (
          <button
            type="button"
            onClick={showPacks}
            className="mt-auto py-1.5 px-1 border border-dashed border-amber-400/70 text-amber-400 text-[9px] font-bold uppercase tracking-wider flex items-center justify-center gap-1 cursor-pointer hover:bg-amber-400/10"
          >
            <Lock className="w-3 h-3 shrink-0" />
            {t.bitsLockedButton}
          </button>
        ) : (
          buyButton(id, spec.price, owned > 0 ? t.bitsOwned : null)
        )}
        {!locked && spec.tier === 5 && owned === 0 && (state?.starlight?.stars ?? 0) >= (state?.starlight?.uses?.festival ?? 5) && (
          <button
            type="button"
            onClick={() => handleWishPiece(id)}
            className="py-1 border border-amber-300/40 text-amber-300 text-[10px] uppercase tracking-wider cursor-pointer hover:border-amber-300"
          >
            {tf(wishArmed === id ? t.bitsWishConfirm : t.bitsWishPiece, { n: state?.starlight?.uses?.festival ?? 5 })}
            {state?.starlight?.guard_on && state.starlight.stars - (state.starlight.uses?.festival ?? 5) < state.starlight.cost && (
              <span className="block normal-case tracking-normal text-[9px] font-bold">{t.starWishStopsGuard}</span>
            )}
          </button>
        )}
        {/* Older servers (one weekly lineup, no groups) have no reserve. */}
        {!locked && owned === 0 && lineup?.groups && spec.tier !== 5 && reserveButton(id)}
      </div>
    );
  };

  const splashAccent = splash?.kind === 'buff' ? lookOf(splash.itemId).accent : '#10b981';

  return (
    <div>
      <div
        className={`@container relative overflow-hidden w-full border ${borderCol} ${bgCard} p-3.5 sm:p-6 flex flex-col font-mono text-xs`}
      >
        <div className={`flex items-center justify-between border-b ${borderCol} pb-3.5 shrink-0`}>
          <h3 className="flex items-center gap-2.5 text-xs uppercase tracking-widest font-semibold">
            <BitShard className="w-3 h-3" />
            {t.bitsShopTitle}
          </h3>
        </div>

        {/* The balance and the tabs, then the tab's content as tall as it
            needs: the page scrolls, like HOME. */}
        <div className="shrink-0 mt-3.5 space-y-4">
          {/* Balance */}
          <div className="flex flex-wrap items-end justify-between gap-2">
            <div className="flex items-center gap-3">
              <BitShard className="w-6 h-6" />
              <div>
                <div className={`text-[10px] uppercase tracking-wider ${textMuted}`}>{t.bitsBalance}</div>
                <div className="text-2xl font-bold tabular-nums leading-tight">
                  {fmt(balance)} <span className="text-sm text-amber-400">BITS</span>
                </div>
              </div>
            </div>
            <div className={`text-[10px] ${textMuted}`}>{tf(t.bitsRate, { n: BITS_PER_HOUR })}</div>
          </div>

          <div className={`relative grid grid-cols-5 border-l border-t ${borderCol} text-[9px] sm:text-[10px] uppercase sm:tracking-wider`} role="tablist">
            <SegmentIndicator activeKey={tab} colorClass="bg-amber-500/10" />
            {(
              [
                ['buffs', t.bitsTabBuffs],
                ['challenges', t.chTab],
                ['furniture', t.bitsTabFurniture],
                ['trade', t.tradeTab],
                ['bank', t.bankTab],
              ] as Array<[ShopTab, string]>
            ).map(([id, label]) => (
              <button
                key={id}
                type="button"
                role="tab"
                aria-selected={tab === id}
                onClick={() => setTab(id)}
                data-seg-active={tab === id}
                className={`px-0.5 sm:px-2.5 py-1.5 border-r border-b ${borderCol} cursor-pointer seg-btn ${
                  tab === id ? 'text-amber-400 font-bold' : `${textMuted} hover:text-amber-400`
                }`}
              >
                {label}
              </button>
            ))}
          </div>
        </div>

        <div className="mt-4 space-y-4">
          {tab === 'furniture' && (
            <div className="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-[10px] uppercase tracking-wider text-amber-400">
                  {lineup ? tf(t.bitsWeeklyResets, { t: formatLeft(new Date(lineup.resets_at).getTime() - now) }) : ''}
                </span>
                <button
                  type="button"
                  onClick={onOpenRoom}
                  className={`px-2.5 py-1 border ${borderCol} text-[10px] uppercase tracking-wider flex items-center gap-1.5 hover:text-emerald-400 hover:border-emerald-500/60 cursor-pointer`}
                >
                  <Home className="w-3.5 h-3.5" />
                  {t.bitsOpenRoom}
                </button>
              </div>
              {!room && !loadError && (
                <div className={`p-6 flex justify-center ${textMuted}`}>
                  <Loader2 className="w-4 h-4 animate-spin" />
                </div>
              )}
              {room && (room.starter_packs?.length ?? 0) > 0 && (
                <StarterPacks
                  ref={packSection}
                  packs={room.starter_packs ?? []}
                  catalog={room.catalog}
                  balance={balance}
                  pulse={packPulse}
                  borderCol={borderCol}
                  textMuted={textMuted}
                  buyButton={(id, price) => buyButton(id, price, null)}
                />
              )}
              {locked && (
                <div className="flex items-center gap-1.5 text-[10px] uppercase tracking-wider font-bold text-amber-400">
                  <Lock className="w-3.5 h-3.5" />
                  {t.bitsLockedHeading}
                </div>
              )}
              {room && reserve && reserveGone && (
                <div className="space-y-1.5">
                  <div className="text-[10px] uppercase tracking-wider text-sky-400 flex items-center gap-1.5">
                    <BookmarkCheck className="w-3.5 h-3.5" />
                    {t.bitsReserveHeading}
                  </div>
                  <div className="grid grid-cols-2 sm:grid-cols-4 @4xl:grid-cols-6 @6xl:grid-cols-8 gap-2">{renderPiece(reserve)}</div>
                  <p className={`text-[10px] font-sans ${textMuted}`}>{t.bitsReserveGone}</p>
                </div>
              )}
              {room &&
                shopSections.map((section) => (
                  <div key={section.every} className="space-y-1.5">
                    {(section.every > 0 || eventGroup) && (
                      <div className="flex items-baseline justify-between gap-2 text-[10px] uppercase tracking-wider">
                        <span className="font-bold" style={section.every === 0 ? { color: eventGroup?.event?.accent } : undefined}>
                          {everyLabel(section.every)}
                        </span>
                        <span className={`tabular-nums ${textMuted}`}>
                          {tf(section.every === 0 ? t.bitsEventEndsIn : t.bitsShopNewIn, {
                            t: formatLeft(new Date(section.resetsAt).getTime() - now),
                          })}
                        </span>
                      </div>
                    )}
                    <div className="grid grid-cols-2 sm:grid-cols-4 @4xl:grid-cols-6 @6xl:grid-cols-8 gap-2">
                      {section.items.map((id) => renderPiece(id))}
                    </div>
                  </div>
                ))}
              <p className={`text-[10px] font-sans ${textMuted}`}>{t.bitsWeeklyHint}</p>
            </div>
          )}

          {tab === 'trade' && (
            <TradeTab
              balance={balance}
              isDark={isDark}
              onShop={(next) => {
                setState(next);
                onPurchased(next);
              }}
              borderCol={borderCol}
              textMuted={textMuted}
            />
          )}

          {tab === 'bank' && state?.bank && (
            <BankPanel
              bank={state.bank}
              balance={balance}
              demo={isDemo()}
              isDark={isDark}
              onBank={async (body) => {
                const next = await api.bits.bank(body);
                setState(next);
                onPurchased(next);
              }}
              borderCol={borderCol}
              textMuted={textMuted}
            />
          )}

          {tab === 'challenges' && (
            <>
              {/* A charm's SHIELD standing between you and the boss. */}
              {state?.defense?.shield && (
                <div className="p-2 border border-sky-300/60 bg-sky-300/5 text-sky-300 text-[10px] font-bold uppercase tracking-wider flex items-center gap-2">
                  <ShieldCheck className="w-3.5 h-3.5" />
                  {tf(t.defShield, { t: new Date(state.defense.shield.until).toLocaleString() })}
                  {state.defense.shield.power > 1 ? tf(t.vitShieldPower, { p: state.defense.shield.power }) : ''}
                </div>
              )}
              <ChallengesTab
                state={state}
                loadError={loadError}
                categories={categories}
                hydraPick={hydraPick}
                onHydraPick={setHydraPick}
                buyButton={buyButton}
                onForfeit={handleForfeitChallenge}
                borderCol={borderCol}
                textMuted={textMuted}
              />
            </>
          )}

          {tab === 'buffs' && (
            <>
              {/* What is on now, one slot each, and each slot is the tab for its own
                  view: the buff shop, the blessings, the starlight. */}
              {state && (
                <section className="space-y-1.5" aria-label={t.buffsNowOn}>
                  <div className={`text-[10px] uppercase tracking-wider ${textMuted}`}>{t.buffsNowOn}</div>
                  <div className={`grid grid-cols-3 border-l border-t ${borderCol}`} role="tablist" aria-label={t.bitsTabBuffs}>
                    {(() => {
                      const worn = state.blessings?.items.find((b) => b.id === state.blessings?.worn);
                      const buff = state.active_buff;
                      const stars = state.starlight;
                      const slots: Array<{ view: BuffsView; label: string; art: React.ReactNode; value: string; sub: string; lit: boolean }> = [
                        {
                          view: 'shop',
                          label: t.nowBuff,
                          art: buff ? <BuffIcon itemId={buff.item_id} className="w-7 h-7" /> : <span className={`w-7 h-7 border border-dashed ${borderCol}`} />,
                          value: buff?.name ?? t.nowNone,
                          sub: buff ? formatLeft(new Date(buff.expires_at).getTime() - now) : '',
                          lit: Boolean(buff),
                        },
                        {
                          view: 'blessings',
                          label: t.nowBlessing,
                          art: worn && CHARM_ART[worn.id] ? <Pixel art={CHARM_ART[worn.id]} className="w-7 h-7" /> : <span className={`w-7 h-7 border border-dashed ${borderCol}`} />,
                          value: worn?.name ?? t.nowNone,
                          sub: worn ? (state.blessings?.attunement ?? 100) < 100 ? tf(t.blessingAttuned, { n: state.blessings?.attunement ?? 100 }) : worn.effect : '',
                          lit: Boolean(worn),
                        },
                        {
                          view: 'starlight',
                          label: t.nowStars,
                          // Nothing worn: an empty socket, like the buff's and the blessing's.
                          art:
                            stars && stars.worn !== false ? (
                              <AstraIcon starlight={stars} className="w-8 h-8" />
                            ) : (
                              <span className={`w-7 h-7 border border-dashed ${borderCol}`} />
                            ),
                          value:
                            stars && stars.worn !== false
                              ? `${stars.charms?.charms.find((c) => c.id === stars.charm)?.name ?? ''} ${tf(t.nowStarsLine, { a: stars.stars, b: stars.max })}`.trim()
                              : t.nowNone,
                          sub: stars && stars.worn !== false && stars.guard_on ? t.nowGuardOn : '',
                          lit: Boolean(stars && stars.worn !== false && stars.stars > 0),
                        },
                      ];
                      return slots.map((slot) => (
                        <button
                          key={slot.view}
                          type="button"
                          onClick={() => setBuffsView(slot.view)}
                          role="tab"
                          aria-selected={buffsView === slot.view}
                          className={`relative min-w-0 h-[4.5rem] p-2 border-r border-b ${borderCol} flex items-center gap-2 text-left cursor-pointer transition-colors ${
                            buffsView === slot.view ? 'bg-amber-500/10' : 'hover:bg-amber-500/5'
                          }`}
                        >
                          {buffsView === slot.view && <span className="absolute inset-x-0 bottom-0 h-0.5 bg-amber-400" aria-hidden />}
                          <span className="hidden sm:flex shrink-0 w-9 h-9 items-center justify-center bg-zinc-950" aria-hidden>
                            {slot.art}
                          </span>
                          <span className="min-w-0">
                            <span className={`block text-[9px] uppercase tracking-[0.14em] ${textMuted}`}>{slot.label}</span>
                            <span className={`block text-[11px] font-bold truncate ${slot.lit ? 'text-amber-400' : textMuted}`}>{slot.value}</span>
                            <span className={`block text-[9px] uppercase tracking-wider truncate h-3.5 ${textMuted}`}>{slot.sub}</span>
                          </span>
                        </button>
                      ));
                    })()}
                  </div>
                </section>
              )}

              {buffsView === 'blessings' && state?.blessings && (
                <BlessingsPanel
                  blessings={state.blessings}
                  balance={balance}
                  demo={isDemo()}
                  onWear={async (id) => {
                    const next = await api.bits.wearBlessing(id);
                    setState(next);
                    onPurchased(next);
                  }}
                  now={now}
                  onUnlock={async (id) => {
                    const next = await api.bits.unlockBlessing(id);
                    setState(next);
                    onPurchased(next);
                  }}
                  borderCol={borderCol}
                  textMuted={textMuted}
                />
              )}

              {buffsView === 'starlight' && state?.starlight && (
                <div className="space-y-1.5">
                  {/* ASTRA, the charm the stars build, beside the sky they light. */}
                  <div className="grid gap-2 sm:grid-cols-[11rem_minmax(0,1fr)] sm:h-[264px] items-stretch">
                    <AstraCharm
                      starlight={state.starlight}
                      now={now}
                      demo={isDemo()}
                      onWear={wearCharm}
                      borderCol={borderCol}
                      textMuted={textMuted}
                    />
                    <StarlightSky starlight={state.starlight} />
                  </div>
                  <p className={`text-[10px] font-sans ${textMuted}`}>{t.starlightHint}</p>
                  <CharmPicker
                    starlight={state.starlight}
                    balance={balance}
                    demo={isDemo()}
                    onWear={wearCharm}
                    now={now}
                    onUnlock={async (id) => {
                      const next = await api.bits.unlockCharm(id);
                      setState(next);
                      onPurchased(next);
                    }}
                    borderCol={borderCol}
                    textMuted={textMuted}
                  />
                  <StarWishes
                    starlight={state.starlight}
                    now={now}
                    formatLeft={formatLeft}
                    onWish={handleWish}
                    granted={granted}
                    grantedUse={grantedUse}
                    grantMs={GRANT_MS}
                    pieceName={(id) => furnitureById.get(id)?.name ?? id}
                    onGo={goToNewLineup}
                  />
                </div>
              )}

              {buffsView === 'shop' && (
              <>
              {/* Running buff */}
              <div className="space-y-1.5">
                <div className={`text-[10px] uppercase tracking-wider ${textMuted}`}>{t.bitsActiveBuff}</div>
                {state?.active_buff ? (
                  <ActiveBuffCard
                    buff={state.active_buff}
                    guardOn={state.starlight?.guard_on ?? false}
                    isDark={isDark}
                    borderCol={borderCol}
                    textMuted={textMuted}
                    onCancel={handleCancelBuff}
                  />
                ) : (
                  // The running card's frame, empty: the page keeps its shape.
                  <div className={`p-3 border border-dashed ${borderCol} flex gap-3 items-center`}>
                    <span className={`shrink-0 w-14 h-14 border border-dashed ${borderCol}`} aria-hidden />
                    <div className="min-w-0 flex-1 space-y-1.5">
                      <div className={`font-bold tracking-wider ${textMuted}`}>{t.bitsNoBuffTitle}</div>
                      <div className={`h-2 border border-dashed ${borderCol}`} aria-hidden />
                      <div className={`text-[10px] font-sans ${textMuted}`}>{t.bitsNoBuff}</div>
                    </div>
                  </div>
                )}
                {cancelNotice && !state?.active_buff && (
                  <div className="p-2 border border-emerald-500/40 text-emerald-400 text-[10px] font-bold tracking-wider">{cancelNotice}</div>
                )}
              </div>

              {/* Catalog */}
              <div className="space-y-1.5">
                <div className={`text-[10px] uppercase tracking-wider ${textMuted}`}>{t.bitsBuffs}</div>
                {loadError && <div className="p-2 border border-rose-500/40 text-rose-400 text-[10px]">{loadError}</div>}
                {!state && !loadError && (
                  <div className={`p-6 flex justify-center ${textMuted}`}>
                    <Loader2 className="w-4 h-4 animate-spin" />
                  </div>
                )}
                {state && (
                  <div className="grid grid-cols-1 sm:grid-cols-2 @4xl:grid-cols-3 @6xl:grid-cols-4 gap-2">
                    {state.buffs.map((buff) => {
                      const look = lookOf(buff.item_id);
                      const ink = isDark ? look.accent : look.ink;
                      const running = state.active_buff?.item_id === buff.item_id;
                      const stats = buffStats(buff, t);
                      const windowLabel =
                        buff.window === 'night'
                          ? t.bitsStatNight
                          : buff.window === 'morning'
                          ? t.bitsStatMorning
                          : buff.window === 'weekend'
                          ? t.bitsStatWeekendOnly
                          : buff.window === 'weather'
                          ? t.bitsStatWeather
                          : buff.rate_now != null
                          ? tf(t.bitsStatLunarNow, { n: buff.rate_now })
                          : null;
                      return (
                        <div
                          key={buff.item_id}
                          className={`buff-card p-3 border flex flex-col gap-2.5 transition-colors ${running ? '' : borderCol}`}
                          style={running ? { borderColor: look.accent, background: look.tint } : undefined}
                        >
                          <div className="flex items-start gap-3">
                            <div
                              className="relative shrink-0 w-14 h-14 flex items-center justify-center border"
                              style={{ background: look.tint, borderColor: `${look.accent}66` }}
                            >
                              <BuffIcon itemId={buff.item_id} className="buff-icon w-10 h-10" />
                              <span
                                className="absolute -top-2 -left-2 px-1 text-[9px] font-bold leading-4 text-zinc-950"
                                style={{ background: look.accent }}
                                title={tf(t.bitsClass, { r: look.rank })}
                              >
                                {look.rank}
                              </span>
                            </div>
                            <div className="min-w-0 flex-1">
                              <div className="flex items-start justify-between gap-2">
                                <div className="font-bold tracking-wider truncate">{buff.name}</div>
                                <span className="shrink-0 flex items-center gap-1 tabular-nums">
                                  <BitShard className="w-2.5 h-2.5" />
                                  <span className="font-bold">{fmt(buff.price)}</span>
                                  <StudyTime bits={buff.price} className={textMuted} />
                                </span>
                              </div>
                              <div className="text-[10px] font-bold mt-0.5" style={{ color: ink }}>
                                {buff.tagline}
                              </div>
                              {windowLabel && <div className={`text-[9px] mt-0.5 ${textMuted}`}>{windowLabel}</div>}
                            </div>
                          </div>
                          <p className={`text-[10px] font-sans leading-relaxed ${textMuted}`}>{buff.detail}</p>
                          {buff.timing && <BuffStart timing={buff.timing} borderCol={borderCol} textMuted={textMuted} />}
                          {stats.length > 0 && (
                            <div className={`grid grid-cols-3 border-l border-t ${borderCol}`}>
                              {stats.map(([label, value]) => (
                                <div key={label} className={`px-1.5 py-1 border-r border-b ${borderCol} min-w-0`}>
                                  <div className={`text-[8px] uppercase tracking-wider ${textMuted}`}>{label}</div>
                                  <div className="text-[10px] font-bold tabular-nums truncate">{value}</div>
                                </div>
                              ))}
                            </div>
                          )}
                          {buff.cooldown_hours != null && (
                            <div className={`text-[9px] uppercase tracking-wider tabular-nums ${textMuted}`}>{tf(t.bitsCooldownAfter, { t: restLength(buff.cooldown_hours) })}</div>
                          )}
                          {buff.odds && omenBuff?.cooldown_hours != null && (
                            <div className={`text-[9px] uppercase tracking-wider tabular-nums ${textMuted}`}>
                              {tf(t.bitsOmenRests, { name: omenBuff.name, t: restLength(omenBuff.cooldown_hours) })}
                            </div>
                          )}
                          {buff.break_even && (
                            <div className="text-[9px] font-bold uppercase tracking-wider tabular-nums">
                              {tf(t.bitsBreakEven, { x: buff.break_even })}
                            </div>
                          )}
                          {buff.max_bonus ? (
                            <div className={`text-[9px] ${textMuted}`}>
                              {tf(t.bitsPayback, { x: (buff.max_bonus / buff.price).toFixed(2) })}
                            </div>
                          ) : null}
                          {buff.odds && omenBuff && (
                            <div className="flex items-center gap-2 p-2 border border-amber-300/60 bg-amber-300/10">
                              <BuffIcon itemId={omenBuff.item_id} className="star-omen-reveal w-9 h-9 shrink-0" />
                              <div className="min-w-0">
                                <div className="text-[8px] uppercase tracking-wider text-amber-300">{t.bitsOmenSaw}</div>
                                <div className="text-xs font-bold uppercase tracking-wider text-amber-200">{omenBuff.name}</div>
                                <div className={`text-[8px] uppercase tracking-wider tabular-nums ${textMuted}`}>
                                  {tf(t.starWishChangesIn, { t: formatLeft(crateTurnsAt - now) })}
                                </div>
                              </div>
                            </div>
                          )}
                          {buff.odds && !omenBuff && (
                            <div className="space-y-1">
                              <div className={`text-[8px] uppercase tracking-wider ${textMuted}`}>{t.bitsCrateOdds}</div>
                              <div className="grid grid-cols-3 gap-1">
                                {buff.odds.map((o) => (
                                  <span
                                    key={o.item_id}
                                    title={o.name}
                                    className={`flex items-center gap-1 px-1 py-0.5 border ${borderCol} text-[9px] tabular-nums`}
                                  >
                                    <BuffIcon itemId={o.item_id} className="w-3.5 h-3.5 shrink-0" />
                                    <span className="truncate">{Math.round(o.chance * 100)}%</span>
                                  </span>
                                ))}
                              </div>
                            </div>
                          )}
                          {buff.needs_category && (
                            <div className="space-y-1 text-[10px]">
                              <span className={`block uppercase tracking-wider text-[8px] ${textMuted}`}>{t.bitsLockedTo}</span>
                              {categories.length > 0 ? (
                                <CategoryChips
                                  categories={categories}
                                  selected={lockTarget ? [String(lockTarget.id)] : []}
                                  onToggle={(id) => setLockCategory(id)}
                                  disabled={busy}
                                  borderCol={borderCol}
                                  textMuted={textMuted}
                                  caption={lockTarget ? `[${lockTarget.code}] ${lockTarget.name}` : null}
                                />
                              ) : (
                                <span className={textMuted}>{t.bitsCategoryNone}</span>
                              )}
                            </div>
                          )}
                          {buyButton(
                            buff.item_id,
                            buff.price,
                            busy
                              ? t.bitsSlotBusy
                              : cooldownLeft(buff.item_id) > 0
                              ? tf(t.bitsCooldownButton, { t: formatLeft(cooldownLeft(buff.item_id)) })
                              : buff.needs_category && !lockTarget
                              ? t.bitsPickCategory
                              : null,
                            look.accent
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}
                <p className={`text-[10px] font-sans ${textMuted}`}>{t.bitsOneAtATime}</p>
              </div>
              </>
              )}
            </>
          )}
        </div>

        {/* Purchase splash: the buff "comes online" / the new piece is shown
            off. A crate rattles shut first, then bursts open on what it held. */}
        {packSplash && room && createPortal(
          <PackSplash
            pack={packSplash}
            catalog={room.catalog}
            isDark={isDark}
            textMuted={textMuted}
            onClose={() => setPackSplash(null)}
            onOpenRoom={onOpenRoom}
          />,
          document.body
        )}
        {splash && (() => {
          const shaking = splash.kind === 'buff' && splash.crate && !crateOpen;
          const label =
            splash.kind === 'piece'
              ? t.bitsSplashPiece
              : shaking
              ? t.bitsCrateOpening
              : splash.crate
              ? t.bitsCrateRolled
              : t.bitsSplashBuff;
          // Over the whole screen and centred in it, wherever the page was
          // scrolled to when the button was pressed.
          return createPortal(
          <div
            key={shaking ? 'crate-shut' : 'open'}
            role="status"
            onClick={closeSplash}
            className={`${splash.kind === 'buff' && !shaking ? 'buff-splash' : ''} fixed inset-0 z-[60] font-mono text-xs flex flex-col items-center justify-center gap-4 cursor-pointer ${
              isDark ? 'bg-zinc-950/92' : 'bg-white/94'
            }`}
            style={{ ['--buff-accent' as string]: shaking ? lookOf('mystery_crate').accent : splashAccent }}
          >
            <div className="relative w-44 h-44 flex items-center justify-center">
              {!shaking && <span className="buff-splash-rays absolute inset-0 rounded-full" aria-hidden />}
              {shaking ? (
                <BuffIcon itemId="mystery_crate" className="crate-shake relative w-24 h-24" />
              ) : splash.kind === 'buff' ? (
                <BuffIcon itemId={splash.itemId} className="buff-splash-icon relative w-24 h-24" />
              ) : (
                <img
                  src={thumbnail(splash.spec)}
                  alt=""
                  className="buff-splash-icon relative"
                  style={{
                    imageRendering: 'pixelated',
                    width: splash.spec.w * 8 * Math.max(1, Math.floor(96 / (Math.max(splash.spec.w, splash.spec.h) * 8))),
                  }}
                />
              )}
            </div>
            <div className="text-center space-y-1 px-6 min-h-16">
              <div
                className="text-[10px] uppercase tracking-[0.3em]"
                style={{ color: shaking ? lookOf('mystery_crate').accent : splashAccent }}
              >
                {label}
              </div>
              {!shaking && (
                <>
                  <div className="text-lg font-bold tracking-wider">
                    {splash.kind === 'buff' ? splash.name : splash.spec.name}
                  </div>
                  <div className={`text-[10px] font-sans ${textMuted}`}>
                    {splash.kind === 'buff' ? t.bitsSplashBuffHint : t.bitsSplashPieceHint}
                  </div>
                </>
              )}
            </div>
            <div className="flex items-center gap-2">
              {splash.kind === 'piece' && (
                <button
                  type="button"
                  autoFocus
                  onClick={(e) => {
                    e.stopPropagation();
                    closeSplash();
                    onOpenRoom();
                  }}
                  className="px-3 py-1.5 bg-emerald-500 text-zinc-950 text-[10px] font-bold uppercase tracking-wider flex items-center gap-1.5 cursor-pointer"
                >
                  <Home className="w-3.5 h-3.5" />
                  {t.bitsSplashPlace}
                </button>
              )}
              <button
                type="button"
                autoFocus={splash.kind === 'buff'}
                onClick={(e) => {
                  e.stopPropagation();
                  closeSplash();
                }}
                className={`px-3 py-1.5 border ${borderCol} text-[10px] uppercase tracking-wider cursor-pointer ${textMuted}`}
              >
                {t.bitsSplashDismiss}
              </button>
            </div>
          </div>,
          document.body
          );
        })()}
      </div>
    </div>
  );
};
