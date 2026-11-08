import React, { useId, useState } from 'react';
import {
  ArrowDownToLine,
  ArrowUpFromLine,
  CircleDollarSign,
  Flame,
  HandCoins,
  Hourglass,
  Landmark,
  Loader2,
  PiggyBank,
  ReceiptText,
  Wallet,
} from 'lucide-react';
import type { BankAction, BankLoan, BankMove, BankState, LoanPlan } from './api';
import { BitShard } from './BitsBadge';
import { tf, useI18n, type Dict } from './i18n';
import { useNotify } from './notify';

// The BANK tab of BITS // EXCHANGE: TYPBOX BANK's loans and vault (backend
// bank.py). Top to bottom: where the BITS are (a donut of wallet, vault and
// what is owed), the two loan plans beside the vault (one card per plan, so
// borrowing turns a card over instead of stacking a new one), then the
// statement of recent movements.

const fmt = (n: number) => n.toLocaleString('en-US');
const pct = (bp: number) => (bp / 100).toLocaleString('en-US', { maximumFractionDigits: 2 });

// One hue per place the BITS sit, the same in both themes (checked with the
// dataviz palette validator against light and dark surfaces). What is owed
// is also hatched, so it never rests on colour alone.
const WALLET = '#0284c7';
const VAULT = '#d97706';
const OWED = '#e11d48';
const OWED_HATCH = `repeating-linear-gradient(135deg, ${OWED} 0 3px, rgba(0,0,0,0.45) 3px 5px)`;

/** Fills and inks that read in both themes (no `dark:` variant in this app). */
const lookFor = (isDark: boolean) => ({
  fill: isDark ? 'bg-black/20' : 'bg-zinc-50',
  track: isDark ? 'bg-white/10' : 'bg-zinc-200',
  amber: isDark ? 'text-amber-300' : 'text-amber-700',
  amberBorder: isDark ? 'border-amber-400/50' : 'border-amber-600/50',
});
type Look = ReturnType<typeof lookFor>;

const Amount: React.FC<{ n: number; className?: string }> = ({ n, className = '' }) => (
  <span className={`inline-flex items-center gap-1 tabular-nums ${className}`}>
    <BitShard className="w-[0.7em] h-[0.7em] shrink-0" />
    {fmt(n)}
  </span>
);

const AmountForm: React.FC<{
  label: string;
  max: number;
  disabled: boolean;
  busy: boolean;
  onSubmit: (amount: number) => void;
  borderCol: string;
  textMuted: string;
  look: Look;
  accent?: string;
}> = ({ label, max, disabled, busy, onSubmit, borderCol, textMuted, look, accent = '#fbbf24' }) => {
  const { t } = useI18n();
  const notify = useNotify();
  const [value, setValue] = useState('');
  const amount = Math.floor(Number(value));
  const entered = Number.isFinite(amount) && amount > 0;
  return (
    <form
      className="flex items-stretch gap-1"
      onSubmit={(e) => {
        e.preventDefault();
        if (disabled || busy || !entered) return;
        // Too much answers with a toast rather than a dead button.
        if (amount > max) {
          notify('error', t.notifyFailed, tf(t.notifyOverMax, { n: fmt(Math.max(0, max)) }));
          return;
        }
        onSubmit(amount);
        setValue('');
      }}
    >
      <input
        type="number"
        inputMode="numeric"
        min={1}
        value={value}
        onChange={(e) => setValue(e.target.value)}
        placeholder={tf(t.bankUpTo, { n: fmt(Math.max(0, max)) })}
        aria-label={`${label} · ${t.bankAmount}`}
        disabled={disabled}
        className={`min-w-0 flex-1 h-9 px-2 ${look.fill} border ${borderCol} text-xs tabular-nums outline-none focus:border-amber-400 disabled:opacity-50`}
      />
      <button
        type="button"
        onClick={() => setValue(String(Math.max(0, max)))}
        disabled={disabled || max <= 0}
        className={`px-2 border ${borderCol} ${textMuted} text-[9px] uppercase cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed`}
      >
        MAX
      </button>
      <button
        type="submit"
        disabled={disabled || busy || !entered}
        className="min-w-[5.5rem] px-3 text-[10px] font-bold uppercase tracking-wider cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed text-zinc-950 flex items-center justify-center"
        style={{ background: accent }}
      >
        {busy ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : label}
      </button>
    </form>
  );
};

/** run(): one action at a time; how it went shows as a toast. */
const useRunner = (fallback: string, failedTitle: string) => {
  const notify = useNotify();
  const [busy, setBusy] = useState<string | null>(null);
  const run = async (key: string, action: () => Promise<void>, done: string) => {
    setBusy(key);
    try {
      await action();
      notify('success', done);
    } catch (err: unknown) {
      notify('error', failedTitle, (err as Error).message || fallback);
    } finally {
      setBusy(null);
    }
  };
  return { busy, run };
};

/** A section's heading: label left, a figure right. */
const Heading: React.FC<{ icon: React.ReactNode; label: string; right?: React.ReactNode; borderCol: string; textMuted: string }> = ({
  icon,
  label,
  right,
  borderCol,
  textMuted,
}) => (
  <div className={`flex items-center justify-between gap-2 border-b ${borderCol} pb-1`}>
    <span className="flex items-center gap-1.5 text-[10px] font-bold uppercase tracking-[0.2em]">
      {icon}
      {label}
    </span>
    {right && <span className={`text-[10px] uppercase tracking-wider tabular-nums ${textMuted}`}>{right}</span>}
  </div>
);

type SliceKey = 'wallet' | 'vault' | 'owed';
interface Slice {
  key: SliceKey;
  label: string;
  note: string;
  value: number;
  color: string;
  icon: React.ReactNode;
}

/**
 * The donut: wallet, vault and what is owed as shares of all three, net worth
 * in the middle. Hovering (or focusing) a ring piece or a legend row brings
 * that piece forward and puts its figures in the middle.
 */
const Holdings: React.FC<{ slices: Slice[]; net: number; textMuted: string; borderCol: string; look: Look }> = ({
  slices,
  net,
  textMuted,
  borderCol,
  look,
}) => {
  const { t } = useI18n();
  const hatchId = useId();
  const [active, setActive] = useState<SliceKey | null>(null);
  const total = slices.reduce((sum, s) => sum + s.value, 0);
  const R = 46;
  const C = 2 * Math.PI * R;
  const shown = slices.filter((s) => s.value > 0);
  const gap = shown.length > 1 ? 2.5 : 0;
  const share = (v: number) => (total > 0 ? v / total : 0);
  const sharePct = (v: number) => `${Math.round(share(v) * 100)}%`;
  const focus = slices.find((s) => s.key === active) ?? null;

  // Each piece starts where the ones before it end.
  const arcs = shown.map((s, i) => {
    const before = shown.slice(0, i).reduce((sum, p) => sum + share(p.value) * C, 0);
    return { slice: s, offset: -before, len: Math.max(0.5, share(s.value) * C - gap) };
  });

  return (
    <div className="grid gap-4 sm:grid-cols-[10rem_minmax(0,1fr)] items-center">
      <figure className="m-0 relative w-40 h-40 mx-auto" aria-label={t.bankChartLabel}>
        <svg viewBox="0 0 120 120" className="w-full h-full -rotate-90" role="img" aria-label={t.bankChartLabel}>
          <defs>
            <pattern id={hatchId} width="5" height="5" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
              <rect width="5" height="5" fill={OWED} />
              <rect width="2" height="5" fill="rgba(0,0,0,0.45)" />
            </pattern>
          </defs>
          <circle cx="60" cy="60" r={R} fill="none" stroke="currentColor" strokeOpacity={0.08} strokeWidth={14} />
          {arcs.map(({ slice, offset, len }) => {
            const on = active === slice.key;
            return (
              <circle
                key={slice.key}
                cx="60"
                cy="60"
                r={R}
                fill="none"
                stroke={slice.key === 'owed' ? `url(#${hatchId})` : slice.color}
                strokeWidth={on ? 18 : 14}
                strokeDasharray={`${len} ${C - len}`}
                strokeDashoffset={offset}
                opacity={active && !on ? 0.35 : 1}
                className="transition-[stroke-width,opacity] duration-150 cursor-pointer"
                onMouseEnter={() => setActive(slice.key)}
                onMouseLeave={() => setActive(null)}
              >
                <title>{`${slice.label} ${fmt(slice.value)} · ${sharePct(slice.value)}`}</title>
              </circle>
            );
          })}
        </svg>
        <figcaption className="absolute inset-0 flex flex-col items-center justify-center text-center pointer-events-none px-6">
          <span className={`text-[9px] uppercase tracking-[0.2em] ${textMuted}`}>{focus ? focus.label : t.bankNetWorth}</span>
          <Amount n={focus ? focus.value : net} className="mt-0.5 text-lg font-bold leading-tight" />
          <span className={`text-[9px] tabular-nums ${textMuted}`}>{focus ? sharePct(focus.value) : total > 0 ? '' : t.bankChartEmpty}</span>
        </figcaption>
      </figure>

      {/* The legend doubles as the table view: every figure in text. */}
      <ul className="m-0 p-0 list-none grid gap-1.5">
        {slices.map((s) => {
          const on = active === s.key;
          return (
            <li
              key={s.key}
              tabIndex={0}
              onMouseEnter={() => setActive(s.key)}
              onMouseLeave={() => setActive(null)}
              onFocus={() => setActive(s.key)}
              onBlur={() => setActive(null)}
              className={`grid grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-x-3 gap-y-1 p-2 border transition-colors outline-none ${
                on ? `${look.amberBorder} ${look.fill}` : `${borderCol} ${look.fill}`
              } ${active && !on ? 'opacity-60' : ''}`}
            >
              <span className="w-3 h-3 shrink-0" style={{ background: s.key === 'owed' ? OWED_HATCH : s.color }} aria-hidden />
              <span className="min-w-0">
                <span className="flex items-center gap-1.5 text-[10px] font-bold uppercase tracking-wider">
                  {s.icon}
                  {s.label}
                </span>
                <span className={`block text-[9px] font-sans truncate ${textMuted}`}>{s.note}</span>
              </span>
              <span className="text-right">
                <Amount n={s.value} className="text-sm font-bold" />
                <span className={`block text-[9px] tabular-nums ${textMuted}`}>{sharePct(s.value)}</span>
              </span>
              <span className={`col-span-3 h-1 ${look.track}`} aria-hidden>
                <span className="block h-full" style={{ width: `${share(s.value) * 100}%`, background: s.key === 'owed' ? OWED_HATCH : s.color }} />
              </span>
            </li>
          );
        })}
      </ul>
    </div>
  );
};

type Plan = BankState['plans'][number];

/** One loan plan: what can be borrowed, or, while a loan runs, what is owed on it. */
const PlanCard: React.FC<{
  plan: Plan | null;
  loan: BankLoan | null;
  balance: number;
  demo: boolean;
  busy: string | null;
  onBorrow: (plan: LoanPlan, amount: number) => void;
  onRepay: (loan: BankLoan, amount: number) => void;
  borderCol: string;
  textMuted: string;
  look: Look;
}> = ({ plan, loan, balance, demo, busy, onBorrow, onRepay, borderCol, textMuted, look }) => {
  const { t } = useI18n();
  const red = loan?.plan === 'emergency';
  const name = loan?.name ?? plan?.name ?? '';
  const rate = loan?.rate_bp ?? plan?.rate_bp ?? 0;
  const grace = loan?.grace_days ?? plan?.grace_days ?? 0;
  const terms = grace ? tf(t.bankGrace, { n: grace, r: pct(rate) }) : tf(t.bankRate, { r: pct(rate) });

  let status: React.ReactNode = null;
  if (loan) {
    // `days`: whole days the loan has run (bank.py), so the grace has this many left.
    const graceLeft = loan.grace_days - loan.days;
    status =
      graceLeft > 0 ? (
        <span className="flex items-center gap-1 text-emerald-500">
          <Hourglass className="w-3 h-3" />
          {tf(t.bankGraceLeft, { n: graceLeft })}
        </span>
      ) : loan.principal > 0 ? (
        <span className="text-rose-500">{tf(t.bankDailyInterest, { n: fmt(Math.max(1, Math.floor((loan.principal * loan.rate_bp) / 10000))) })}</span>
      ) : null;
  }

  return (
    <article
      className={`flex-1 flex flex-col gap-2 p-3 border ${red ? 'border-rose-500/60 bg-rose-500/5' : loan ? 'border-sky-500/40 bg-sky-500/5' : borderCol}`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className={`flex items-center gap-2 text-[11px] font-bold tracking-wider ${red ? 'text-rose-300' : ''}`}>
          {name}
          {loan && !red && <span className="px-1 py-px bg-sky-500 text-zinc-950 text-[8px] tracking-widest">{t.bankActive}</span>}
        </span>
        <span className={`px-1.5 py-0.5 border text-[9px] font-bold uppercase tracking-wider ${red ? 'border-rose-400/60 text-rose-400' : `${look.amberBorder} ${look.amber}`}`}>
          {terms}
        </span>
      </div>

      {loan ? (
        <>
          <div className="flex items-baseline justify-between gap-2">
            <span className={`text-[9px] uppercase tracking-wider ${textMuted}`}>{t.bankOwedLabel}</span>
            <Amount n={loan.owed} className="text-xl font-bold" />
          </div>
          <div className={`h-1.5 ${look.track}`} aria-hidden>
            <div className="h-full bg-emerald-400" style={{ width: `${(loan.paid / Math.max(1, loan.paid + loan.owed)) * 100}%` }} />
          </div>
          <div className={`flex flex-wrap justify-between gap-x-3 gap-y-1 text-[9px] uppercase tracking-wider tabular-nums ${textMuted}`}>
            <span>{tf(t.bankPaidOf, { p: fmt(loan.paid), t: fmt(loan.paid + loan.owed) })}</span>
            <span>{tf(t.bankOwedSplit, { p: fmt(loan.principal), i: fmt(loan.interest) })}</span>
          </div>
          {status && <div className="text-[9px] font-bold uppercase tracking-wider">{status}</div>}
          <div className="mt-auto pt-1">
            <AmountForm
              label={t.bankRepay}
              max={Math.min(loan.owed, balance)}
              disabled={demo}
              busy={busy === `repay-${loan.id}`}
              onSubmit={(amount) => onRepay(loan, amount)}
              borderCol={borderCol}
              textMuted={textMuted}
              look={look}
              accent="#34d399"
            />
          </div>
        </>
      ) : plan ? (
        <>
          <div className="flex items-baseline justify-between gap-2">
            <span className={`text-[9px] uppercase tracking-wider ${textMuted}`}>{t.bankAvailable}</span>
            <Amount n={plan.limit} className={`text-xl font-bold ${plan.limit > 0 ? '' : textMuted}`} />
          </div>
          {plan.cap !== undefined && (
            <div className={`h-1.5 ${look.track}`} aria-hidden>
              <div className="h-full bg-amber-400/70" style={{ width: `${Math.min(100, (plan.limit / Math.max(1, plan.cap)) * 100)}%` }} />
            </div>
          )}
          <p className={`m-0 text-[10px] font-sans ${textMuted}`}>
            {plan.limit <= 0
              ? t.bankNoLimit
              : plan.per_hour !== undefined && plan.cap !== undefined
              ? tf(plan.id === 'study' ? t.bankStudyLimitHint : t.bankStandardLimitHint, { r: plan.per_hour, c: fmt(plan.cap) })
              : null}
          </p>
          <div className="mt-auto pt-1">
            <AmountForm
              label={t.bankBorrow}
              max={plan.limit}
              disabled={demo || plan.limit <= 0}
              busy={busy === `borrow-${plan.id}`}
              onSubmit={(amount) => onBorrow(plan.id, amount)}
              borderCol={borderCol}
              textMuted={textMuted}
              look={look}
            />
          </div>
        </>
      ) : null}
    </article>
  );
};

const KIND_LABEL: Record<BankMove['kind'], (t: Dict) => string> = {
  loan: (t) => t.bankKindLoan,
  repay: (t) => t.bankKindRepay,
  deposit: (t) => t.bankKindDeposit,
  withdraw: (t) => t.bankKindWithdraw,
};
const KIND_ICON: Record<BankMove['kind'], React.ReactNode> = {
  loan: <HandCoins className="w-3.5 h-3.5 text-sky-400" />,
  repay: <CircleDollarSign className="w-3.5 h-3.5 text-emerald-400" />,
  deposit: <ArrowDownToLine className="w-3.5 h-3.5 text-amber-400" />,
  withdraw: <ArrowUpFromLine className="w-3.5 h-3.5 text-amber-400" />,
};
/** Into the wallet (+) or out of it (−). */
const INTO_WALLET: Record<BankMove['kind'], boolean> = { loan: true, withdraw: true, repay: false, deposit: false };

export const BankPanel: React.FC<{
  bank: BankState;
  balance: number;
  demo: boolean;
  onBank: (body: BankAction) => Promise<void>;
  isDark: boolean;
  borderCol: string;
  textMuted: string;
}> = ({ bank, balance, demo, onBank, isDark, borderCol, textMuted }) => {
  const { t } = useI18n();
  const look = lookFor(isDark);
  const { busy, run } = useRunner(t.bankFailed, t.notifyFailed);
  const [vaultMode, setVaultMode] = useState<'deposit' | 'withdraw'>('deposit');
  const emergency = bank.loans.filter((l) => l.plan === 'emergency');
  const vault = bank.vault;
  const done = (kind: BankMove['kind'], n: number) => tf(t.bankDone, { what: KIND_LABEL[kind](t), n: fmt(n) });
  const planName = (id: string) =>
    bank.plans.find((p) => p.id === id)?.name ?? bank.loans.find((l) => l.plan === id)?.name ?? (id ? `${id.toUpperCase()} LOAN` : '');

  const slices: Slice[] = [
    { key: 'wallet', label: t.bankWallet, note: t.bankWalletNote, value: Math.max(0, balance), color: WALLET, icon: <Wallet className="w-3 h-3" /> },
    { key: 'vault', label: t.bankVault, note: t.bankVaultNote, value: vault.balance, color: VAULT, icon: <PiggyBank className="w-3 h-3" /> },
    { key: 'owed', label: t.bankOwedLabel, note: t.bankOwedNote, value: bank.owed, color: OWED, icon: <Landmark className="w-3 h-3" /> },
  ];
  const net = balance + vault.balance - bank.owed;

  // What the vault pays at the end of today, and how much study it still wants.
  const today = vault.today_minutes;
  const tonight = Math.min(vault.day_cap, Math.floor((vault.balance * vault.rate_bp) / 10000));
  const todayLine =
    vault.balance <= 0
      ? t.bankTodayEmpty
      : today === undefined
      ? null
      : today >= vault.study_minutes
      ? tf(t.bankTodayDone, { n: fmt(tonight) })
      : tf(t.bankTodayLeft, { m: vault.study_minutes - today, n: fmt(tonight) });

  const history = bank.history;

  return (
    <div className="space-y-4">
      {/* Where the BITS are, at a glance. */}
      <section
        className="relative overflow-hidden p-3 sm:p-4 border border-amber-400/30 space-y-3"
        style={{ background: 'linear-gradient(135deg, rgba(251,191,36,0.08), rgba(0,0,0,0) 55%), repeating-linear-gradient(45deg, rgba(255,255,255,0.015) 0 6px, transparent 6px 12px)' }}
        aria-label={t.bankTitle}
      >
        <div className="flex items-center gap-2 text-[11px] font-bold uppercase tracking-[0.3em] text-amber-400">
          <Landmark className="w-4 h-4" />
          {t.bankTitle}
        </div>
        <Holdings slices={slices} net={net} textMuted={textMuted} borderCol={borderCol} look={look} />
      </section>

      {emergency.length > 0 && (
        <div className="p-3 border border-rose-500/60 bg-rose-500/10 text-rose-200 text-[10px] font-sans flex gap-2">
          <Flame className="w-4 h-4 shrink-0 text-rose-400" />
          <span>{tf(t.bankEmergency, { r: pct(emergency[0].rate_bp) })}</span>
        </div>
      )}

      {/* LOANS beside the VAULT; both columns stretch to the same height and
          their cards grow to fill it, forms pinned to the bottom. */}
      <div className="grid gap-3 lg:grid-cols-2">
        <section className="flex flex-col gap-2" aria-label={t.bankLoans}>
          <Heading
            icon={<HandCoins className="w-3.5 h-3.5" />}
            label={t.bankLoans}
            right={bank.owed > 0 ? tf(t.bankOwed, { n: fmt(bank.owed) }) : null}
            borderCol={borderCol}
            textMuted={textMuted}
          />
          {[
            ...emergency.map((loan) => ({ key: `e-${loan.id}`, plan: null as Plan | null, loan })),
            ...bank.plans.map((plan) => ({
              key: plan.id,
              plan,
              loan: bank.loans.find((l) => l.plan === plan.id) ?? null,
            })),
          ].map(({ key, plan, loan }) => (
            <PlanCard
              key={key}
              plan={plan}
              loan={loan}
              balance={balance}
              demo={demo}
              busy={busy}
              onBorrow={(id, amount) => run(`borrow-${id}`, () => onBank({ action: 'borrow', plan: id, amount }), done('loan', amount))}
              onRepay={(l, amount) =>
                run(`repay-${l.id}`, () => onBank({ action: 'repay', loan: l.id, amount }), done('repay', Math.min(amount, l.owed)))
              }
              borderCol={borderCol}
              textMuted={textMuted}
              look={look}
            />
          ))}
        </section>

        <section className="flex flex-col gap-2" aria-label={t.bankVault}>
          <Heading
            icon={<PiggyBank className="w-3.5 h-3.5" />}
            label={t.bankVault}
            right={tf(t.bankRate, { r: pct(vault.rate_bp) })}
            borderCol={borderCol}
            textMuted={textMuted}
          />
          <article
            className="flex-1 flex flex-col gap-3 p-3 border border-amber-400/40"
            style={{ background: 'radial-gradient(80% 100% at 100% 0%, rgba(251,191,36,0.1), transparent 60%)' }}
          >
            <div className="flex items-center gap-3">
              <span className={`shrink-0 w-12 h-12 flex items-center justify-center border-2 border-amber-400/70 rounded-full ${look.fill}`}>
                <PiggyBank className="w-6 h-6 text-amber-400" />
              </span>
              <span className="min-w-0">
                <Amount n={vault.balance} className="text-2xl font-bold" />
                {vault.interest > 0 && <span className="block text-[9px] uppercase tracking-wider text-emerald-500">{tf(t.bankVaultEarned, { n: fmt(vault.interest) })}</span>}
              </span>
            </div>

            {/* Today's study against what makes the day pay. */}
            {today !== undefined && (
              <div className="space-y-1">
                <div className={`flex justify-between text-[9px] uppercase tracking-wider tabular-nums ${textMuted}`}>
                  <span>{tf(t.bankToday, { m: Math.min(today, vault.study_minutes), n: vault.study_minutes })}</span>
                  {vault.balance > 0 && <span className={look.amber}>+{fmt(tonight)}</span>}
                </div>
                <div className={`h-1.5 ${look.track}`} aria-hidden>
                  <div
                    className={`h-full ${today >= vault.study_minutes ? 'bg-emerald-400' : 'bg-amber-400'}`}
                    style={{ width: `${Math.min(100, (today / Math.max(1, vault.study_minutes)) * 100)}%` }}
                  />
                </div>
              </div>
            )}
            {todayLine && <p className="m-0 text-[10px] font-sans">{todayLine}</p>}
            <p className={`m-0 text-[10px] font-sans ${textMuted}`}>
              {tf(t.bankVaultHint, { r: pct(vault.rate_bp), c: fmt(vault.day_cap), m: vault.study_minutes })}
            </p>

            {/* The vault's own ledger: in, out, what it paid, what it pays tonight. */}
            <dl className={`m-0 grid grid-cols-2 sm:grid-cols-4 border-l border-t ${borderCol}`}>
              {(
                [
                  [t.bankVaultIn, vault.deposited],
                  [t.bankVaultOut, vault.withdrawn],
                  [t.bankVaultPaid, vault.interest],
                  [t.bankVaultTonight, vault.balance > 0 && (today ?? 0) >= vault.study_minutes ? tonight : 0],
                ] as Array<[string, number]>
              ).map(([label, n]) => (
                <div key={label} className={`p-2 border-r border-b ${borderCol} ${look.fill} min-w-0`}>
                  <dt className={`text-[8px] uppercase tracking-[0.18em] truncate ${textMuted}`}>{label}</dt>
                  <dd className="m-0 mt-0.5">
                    <Amount n={n} className="text-xs font-bold" />
                  </dd>
                </div>
              ))}
            </dl>

            <div className="mt-auto space-y-2">
              <div className={`grid grid-cols-2 border ${borderCol}`} role="tablist">
                {(['deposit', 'withdraw'] as const).map((mode) => (
                  <button
                    key={mode}
                    type="button"
                    role="tab"
                    aria-selected={vaultMode === mode}
                    onClick={() => setVaultMode(mode)}
                    className={`h-8 flex items-center justify-center gap-1.5 text-[10px] font-bold uppercase tracking-wider cursor-pointer ${
                      vaultMode === mode ? `bg-amber-400/15 ${look.amber}` : textMuted
                    }`}
                  >
                    {mode === 'deposit' ? <ArrowDownToLine className="w-3.5 h-3.5" /> : <ArrowUpFromLine className="w-3.5 h-3.5" />}
                    {mode === 'deposit' ? t.bankDeposit : t.bankWithdraw}
                  </button>
                ))}
              </div>
              <AmountForm
                key={vaultMode}
                label={vaultMode === 'deposit' ? t.bankDeposit : t.bankWithdraw}
                max={vaultMode === 'deposit' ? balance : vault.balance}
                disabled={demo}
                busy={busy === vaultMode}
                onSubmit={(amount) => run(vaultMode, () => onBank({ action: vaultMode, amount }), done(vaultMode, amount))}
                borderCol={borderCol}
                textMuted={textMuted}
                look={look}
                accent={vaultMode === 'deposit' ? '#fbbf24' : '#34d399'}
              />
            </div>
          </article>
        </section>
      </div>

      {/* The statement: the last movements, newest first. */}
      {history && (
        <section className="space-y-2" aria-label={t.bankStatement}>
          <Heading icon={<ReceiptText className="w-3.5 h-3.5" />} label={t.bankStatement} borderCol={borderCol} textMuted={textMuted} />
          {history.length === 0 ? (
            <div className={`p-3 border border-dashed ${borderCol} text-[10px] font-sans ${textMuted}`}>{t.bankStatementEmpty}</div>
          ) : (
            <ul className="m-0 p-0 list-none grid gap-x-4 sm:grid-cols-2">
              {history.map((m) => {
                const into = INTO_WALLET[m.kind];
                const at = new Date(m.at);
                return (
                  <li key={m.id} className={`flex items-center gap-2.5 py-1.5 border-b ${borderCol} text-[10px]`}>
                    {KIND_ICON[m.kind]}
                    <span className="min-w-0 flex-1">
                      <span className="block font-bold uppercase tracking-wider truncate">
                        {KIND_LABEL[m.kind](t)}
                        {m.plan && <span className={`font-normal ${textMuted}`}> · {planName(m.plan)}</span>}
                      </span>
                      <span className={`block text-[9px] tabular-nums ${textMuted}`}>
                        {at.toLocaleDateString('en-US', { month: 'short', day: 'numeric' })}{' '}
                        {at.toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit', hour12: false })}
                      </span>
                    </span>
                    <span className="font-bold tabular-nums">
                      {into ? '+' : '−'}
                      {fmt(m.amount)}
                    </span>
                  </li>
                );
              })}
            </ul>
          )}
        </section>
      )}
    </div>
  );
};
