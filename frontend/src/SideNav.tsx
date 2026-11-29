import React, { useEffect, useState } from 'react';
import { Armchair, BarChart3, Home, LogIn, LogOut, Settings, Share2, Terminal } from 'lucide-react';
import { useI18n } from './i18n';
import { useNavTarget } from './pageSwitch';
import { ThemeToggleIcon } from './ThemeToggleIcon';

// The site's navigation, one element at every size so what lives in it (the
// noise mixer above all, which owns the audio) stays mounted when the window
// crosses the breakpoint.
// - From lg up: a rail fixed to the left edge, one width (no folding): the
//   pages as large icons over their names, the tools below as icons alone
//   (named in a tooltip). Its width and the page's room for it are CSS
//   (index.css: .nav-rail / .nav-offset).
// - Below lg: a dock floating at the bottom centre of the screen (one width
//   up to a cap, so it stays put and compact however wide the window is) with
//   the five pages and SIGN OUT (SIGN IN for a guest); SHARE CARD, NOISE, the
//   theme and the signed-in user's avatar sit as icons in the header's
//   top-right corner.
//   The <nav> itself only spans the bottom edge and lets taps through; the
//   dock's look (blur, shadow) is on the inner list, because a backdrop-filter
//   or transform on <nav> would trap the header tools' position: fixed.

export type MainView = 'home' | 'data' | 'bits' | 'room' | 'settings';
const PAGES: MainView[] = ['home', 'bits', 'room', 'data', 'settings'];

// The old SHOW NAMES setting (the rail no longer folds): cleared once.
try {
  localStorage.removeItem('typbox_nav_expanded');
} catch {
  // Storage can be off.
}

interface SideNavProps {
  view: MainView;
  onHome: () => void;
  onBits: () => void;
  onData: () => void;
  onRoom: () => void;
  onSettings: () => void;
  onCommand: () => void;
  onCard: () => void;
  onToggleTheme: () => void;
  onSignIn: () => void;
  /** Signed in only: SIGN OUT among the tools (in the demo it leaves the demo). */
  onSignOut?: () => void;
  isDark: boolean;
  /** The noise mixer (AmbientSoundControl, nav variant). */
  sound: React.ReactNode;
  /** The signed-in user's avatar and name; null for a guest. */
  user: { avatar: React.ReactNode; name: string } | null;
  background: string;
  borderCol: string;
  textMuted: string;
}

/** BITS as a currency mark: the shard's diamond in outline, a smaller one
 *  inside, in the row's own colour like every other icon here. */
const BitsMark: React.FC<{ className?: string }> = ({ className }) => (
  <svg viewBox="0 0 16 16" className={className} fill="none" stroke="currentColor" strokeLinejoin="round" aria-hidden>
    <path d="M8 1.5 14.5 8 8 14.5 1.5 8Z" strokeWidth="1.5" />
    <path d="M8 5.25 10.75 8 8 10.75 5.25 8Z" strokeWidth="1.25" />
  </svg>
);

const NavButton: React.FC<{
  label: string;
  icon: React.ReactNode;
  active?: boolean;
  /** One of the bottom bar's tabs below lg (icon over a small name). */
  tab?: boolean;
  /** Below lg: an icon square in the header's top-right corner. */
  tool?: boolean;
  /** Armed for a second tap (SIGN OUT): red, with a fuse burning down. */
  armed?: boolean;
  onClick: () => void;
  textMuted: string;
  className?: string;
}> = ({ label, icon, active, tab, tool, armed, onClick, textMuted, className = '' }) => (
  <button
    type="button"
    onClick={onClick}
    aria-label={label}
    title={tab ? undefined : label}
    aria-current={active ? 'page' : undefined}
    className={`relative w-full h-11 flex items-center gap-3 px-5 lg:justify-center lg:px-0 font-mono text-[11px] uppercase tracking-wider transition-colors cursor-pointer ${
      tab
        ? 'max-lg:h-14 max-lg:flex-col max-lg:justify-center max-lg:gap-1 max-lg:px-0 max-lg:text-[9px] max-lg:tracking-normal lg:h-16 lg:flex-col lg:gap-1.5 lg:text-[9px] lg:tracking-[0.12em]'
        : 'lg:h-12'
    } ${tool ? `max-lg:w-[30px] max-lg:h-[30px] sm:max-lg:w-9 sm:max-lg:h-9 max-lg:px-0 max-lg:justify-center max-lg:border ${'border-[var(--tb-border)]'}` : ''} ${
      armed
        ? 'text-rose-400 bg-rose-500/10'
        : active
        ? `text-emerald-400 ${tab ? '' : 'bg-emerald-500/10'}`
        : `${textMuted} hover:text-emerald-400 ${tab ? '' : 'hover:bg-emerald-500/5'}`
    } ${className}`}
  >
    {armed && <span className="signout-fuse absolute left-0 bottom-0 h-0.5 w-full bg-rose-400" aria-hidden />}
    {active && !tab && (
      <span
        className={`absolute bg-emerald-400 left-0 inset-y-1.5 w-0.5 ${tab ? 'max-lg:inset-y-auto max-lg:top-0 max-lg:inset-x-3 max-lg:w-auto max-lg:h-0.5' : ''}`}
        aria-hidden
      />
    )}
    <span
      className={`w-5 h-5 flex items-center justify-center shrink-0 ${
        tab ? 'nav-tab-icon lg:w-6 lg:h-6 lg:[&>svg]:w-6 lg:[&>svg]:h-6' : 'lg:[&>svg]:w-5 lg:[&>svg]:h-5'
      } ${armed ? 'signout-armed' : ''}`}
      data-on={active ? '' : undefined}
      aria-hidden
    >
      {icon}
    </span>
    <span className={`truncate whitespace-nowrap ${tab ? 'max-w-full px-0.5' : 'lg:hidden'} ${tool ? 'max-lg:hidden' : ''}`}>{label}</span>
  </button>
);

const SIGN_OUT_FUSE_MS = 3000;

/** SIGN OUT in two taps: the first arms it (red, TAP AGAIN, a fuse burning
 *  down for three seconds), the second signs out; left alone it disarms. */
const SignOutButton: React.FC<{ tab?: boolean; onSignOut: () => void; textMuted: string; className?: string }> = ({
  tab,
  onSignOut,
  textMuted,
  className,
}) => {
  const { t } = useI18n();
  const [armed, setArmed] = useState(false);
  useEffect(() => {
    if (!armed) return;
    const id = window.setTimeout(() => setArmed(false), SIGN_OUT_FUSE_MS);
    return () => window.clearTimeout(id);
  }, [armed]);
  return (
    <NavButton
      tab={tab}
      armed={armed}
      label={armed ? t.signOutConfirm : t.signOut}
      icon={<LogOut className="w-4 h-4" />}
      onClick={() => (armed ? onSignOut() : setArmed(true))}
      textMuted={textMuted}
      className={className}
    />
  );
};

export const SideNav: React.FC<SideNavProps> = ({
  view,
  onHome,
  onBits,
  onData,
  onRoom,
  onSettings,
  onCommand,
  onCard,
  onToggleTheme,
  onSignIn,
  onSignOut,
  isDark,
  sound,
  user,
  background,
  borderCol,
  textMuted,
}) => {
  const { t } = useI18n();
  // Light the page asked for at once, while it is still being drawn.
  const pending = useNavTarget() as MainView | null;
  const current = pending ?? view;
  // Where the sliding marker sits: the pages in the order they are listed.
  const markerAt = PAGES.indexOf(current);

  const pick = (action: () => void) => () => action();

  return (
    <>
      <nav
        aria-label={t.navLabel}
        className={[
          'nav-rail fixed z-40 flex',
          // Phones and tablets: a strip along the bottom edge holding the dock.
          'max-lg:inset-x-0 max-lg:bottom-0 max-lg:justify-center max-lg:px-3 max-lg:pb-[calc(0.75rem+env(safe-area-inset-bottom))] max-lg:pointer-events-none',
          // Desktop: a rail down the left edge (its width is .nav-rail's).
          `lg:left-0 lg:top-0 lg:bottom-0 lg:z-30 lg:flex-col lg:border-r ${borderCol} lg:bg-[var(--nav-bg)] lg:overflow-x-hidden lg:overflow-y-auto lg:overscroll-contain`,
        ].join(' ')}
        style={{ '--nav-bg': background } as React.CSSProperties}
      >
        {/* Desktop: who is signed in, at the top (a guest gets the way in). */}
        <div className={`hidden lg:flex shrink-0 h-16 items-center justify-center border-b ${borderCol}`}>
          {user ? (
            <button
              type="button"
              onClick={pick(onSettings)}
              aria-label={user.name}
              title={user.name}
              className="flex items-center justify-center cursor-pointer [&>*]:scale-[1.35]"
            >
              {user.avatar}
            </button>
          ) : (
            <button
              type="button"
              onClick={onSignIn}
              aria-label={t.signIn}
              title={t.signIn}
              className={`flex items-center justify-center cursor-pointer ${textMuted} hover:text-emerald-400`}
            >
              <LogIn className="w-5 h-5" aria-hidden />
            </button>
          )}
        </div>

        {/* The pages: the dock's tabs below lg, the rail's rows from lg up. */}
        <div
          className={`nav-dock tb-corners relative flex min-w-0 lg:flex-none lg:block lg:py-2 lg:space-y-0.5 max-lg:pointer-events-auto max-lg:w-full max-lg:max-w-md max-lg:border ${borderCol} max-lg:bg-[color-mix(in_srgb,var(--nav-bg)_84%,transparent)] max-lg:backdrop-blur-md max-lg:shadow-[0_10px_30px_-8px_rgba(0,0,0,0.35)]`}
        >
          {/* One marker for the current page, gliding to the next one rather
              than blinking from row to row (index.css .nav-marker). */}
          <span
            className="nav-marker pointer-events-none absolute"
            style={{ '--i': Math.max(0, markerAt), opacity: markerAt < 0 ? 0 : 1 } as React.CSSProperties}
            aria-hidden
          />
          <NavButton tab label={t.navHome} icon={<Home className="w-4 h-4" />} active={current === 'home'} onClick={pick(onHome)} textMuted={textMuted} />
          <NavButton tab label={t.navBits} icon={<BitsMark className="w-4 h-4" />} active={current === 'bits'} onClick={pick(onBits)} textMuted={textMuted} />
          <NavButton tab label={t.navRoom} icon={<Armchair className="w-4 h-4" />} active={current === 'room'} onClick={pick(onRoom)} textMuted={textMuted} />
          <NavButton tab label={t.navData} icon={<BarChart3 className="w-4 h-4" />} active={current === 'data'} onClick={pick(onData)} textMuted={textMuted} />
          <NavButton tab label={t.navSettings} icon={<Settings className="w-4 h-4" />} active={current === 'settings'} onClick={pick(onSettings)} textMuted={textMuted} />
          {/* Below lg the sixth tab is the way out (or in, for a guest). */}
          {onSignOut ? (
            <SignOutButton tab onSignOut={onSignOut} textMuted={textMuted} className="lg:hidden" />
          ) : (
            <NavButton tab label={t.signIn} icon={<LogIn className="w-4 h-4" />} onClick={onSignIn} textMuted={textMuted} className="lg:hidden" />
          )}
        </div>

        {/* The tools: at the rail's foot from lg up; below lg, SHARE CARD,
            NOISE and the theme sit in the header's top-right corner (COMMAND
            needs a keyboard, and SIGN OUT has its tab). */}
        <div
          className={[
            `shrink-0 lg:mt-auto lg:border-t ${borderCol} lg:py-2 lg:space-y-0.5`,
            'max-lg:fixed max-lg:top-0 max-lg:right-2 max-lg:pointer-events-auto max-lg:h-13 sm:max-lg:h-16 max-lg:flex max-lg:items-center max-lg:gap-0.5 sm:max-lg:gap-1',
          ].join(' ')}
        >
          <NavButton label={t.navCommand} icon={<Terminal className="w-4 h-4" />} onClick={pick(onCommand)} textMuted={textMuted} className="max-lg:hidden" />
          <NavButton tool label={t.navCard} icon={<Share2 className="w-4 h-4" />} onClick={pick(onCard)} textMuted={textMuted} />
          {sound}
          <NavButton
            tool
            label={isDark ? t.navLightMode : t.navDarkMode}
            icon={<ThemeToggleIcon showSun={isDark} className="w-4 h-4" />}
            onClick={onToggleTheme}
            textMuted={textMuted}
          />
          {onSignOut && <SignOutButton onSignOut={onSignOut} textMuted={textMuted} className="max-lg:hidden" />}
          {/* Below lg: who is signed in, last in the corner (opens the profile). */}
          {user && (
            <button
              type="button"
              onClick={pick(onSettings)}
              aria-label={user.name}
              className="lg:hidden w-[34px] h-[34px] sm:w-10 sm:h-10 ml-1 flex items-center justify-center border border-[var(--tb-border)] cursor-pointer [&>*]:scale-125"
            >
              {user.avatar}
            </button>
          )}
        </div>

      </nav>
    </>
  );
};
