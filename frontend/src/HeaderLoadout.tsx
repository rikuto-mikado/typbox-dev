import React from 'react';
import type { BitsActiveBuff } from './api';
import { lookOf } from './buffArt';
import { BuffIcon } from './BuffIcon';
import { useI18n } from './i18n';

// The header's right-hand corner (beside SHARE, NOISE and the theme on
// narrow screens): the running buff, as one icon socket. Buffs are a single
// timed slot, so they belong up here; BLESSINGS are permanent per-category
// bindings and live on the BITS page's BLESSINGS view instead. An empty
// socket keeps its place, drawn as an empty mount, so the row never shifts.
// It opens the buff shop.

/** The two views of the BITS page's BOOSTS tab. */
export type LoadoutSlot = 'shop' | 'blessings';

const Socket: React.FC<{
  title: string;
  lit: boolean;
  glow?: string;
  /** 0..1 along the socket's foot (time left, attunement), if it has one. */
  meter?: number;
  onClick: () => void;
  borderCol: string;
  children?: React.ReactNode;
}> = ({ title, lit, glow = '#fbbf24', meter, onClick, borderCol, children }) => (
  <button
    type="button"
    onClick={onClick}
    aria-label={title}
    className={`loadout-socket relative w-7 h-7 max-[379px]:w-6 max-[379px]:h-6 sm:w-10 sm:h-10 flex items-center justify-center border cursor-pointer transition-colors ${
      lit ? '' : `${borderCol} border-dashed`
    }`}
    style={lit ? ({ borderColor: `${glow}99`, '--socket-glow': glow } as React.CSSProperties) : undefined}
  >
    {lit ? (
      <>
        <span
          className="absolute inset-0 pointer-events-none"
          style={{ background: `radial-gradient(circle at 50% 55%, ${glow}2e, transparent 72%)` }}
          aria-hidden
        />
        <span className="relative">{children}</span>
        {meter != null && (
          <span className="absolute inset-x-1 bottom-0.5 h-0.5 bg-white/10" aria-hidden>
            <span className="block h-full" style={{ width: `${Math.max(4, Math.min(100, meter * 100))}%`, background: glow }} />
          </span>
        )}
      </>
    ) : (
      <span className="loadout-empty" aria-hidden />
    )}
  </button>
);

export const HeaderLoadout: React.FC<{
  buff: BitsActiveBuff | null;
  onOpen: () => void;
  borderCol: string;
}> = ({ buff, onOpen, borderCol }) => {
  const { t } = useI18n();
  // What is left of the buff, by minutes or by uses (the header refetches
  // when it runs out, so a buff here is always live).
  const buffMeter =
    buff?.total_minutes && buff.remaining_minutes != null
      ? buff.remaining_minutes / buff.total_minutes
      : buff?.total_uses && buff.remaining_uses != null
      ? buff.remaining_uses / buff.total_uses
      : undefined;
  const buffLook = buff ? lookOf(buff.item_id) : null;
  return (
    <div className="flex items-center gap-1 sm:gap-1.5" role="group" aria-label={t.buffsNowOn}>
      <Socket
        title={buff ? `${t.nowBuff} · ${buff.name}` : `${t.nowBuff} · ${t.nowNone}`}
        lit={Boolean(buff)}
        glow={buffLook?.accent}
        meter={buffMeter}
        onClick={onOpen}
        borderCol={borderCol}
      >
        {buff && <BuffIcon itemId={buff.item_id} className="w-5 h-5 sm:w-7 sm:h-7" />}
      </Socket>
    </div>
  );
};
