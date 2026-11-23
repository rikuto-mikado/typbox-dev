// Pixel charms for the BLESSINGS (backend tracker/blessings.py), one per
// blessing, 16 x 16, worn on the category they are bound to. Same format as
// challengeArt.ts: '.' is transparent, every other character keys the
// palette; all are drawn as the left half and mirrored.

import type { PixelArt } from './challengeArt';

const K = '#0b0b0e';
const GOLD = { g: '#d97706', G: '#fbbf24', h: '#fef3c7' };
const SILVER = { s: '#94a3b8', S: '#e2e8f0', d: '#475569' };

/** Left half + its mirror image. */
const sym = (half: string[]): string[] => half.map((row) => row + [...row].reverse().join(''));

export const BLESSING_ART: Record<string, PixelArt> = {
  // MONOLITH: a tall slab of dark stone on a silver chain, a seam of light in it.
  monolith: {
    palette: { k: K, ...SILVER, n: '#27272a', N: '#52525b', l: '#a5f3fc' },
    rows: sym([
      '.......k',
      '......ks',
      '.......k',
      '.....kkk',
      '.....kNn',
      '.....kNn',
      '.....kNn',
      '.....kNl',
      '.....kNn',
      '.....kNn',
      '.....kNn',
      '.....kNn',
      '.....kNn',
      '.....kNn',
      '....kkkk',
      '....kddd',
    ]),
  },
  // METRONOME: a brass metronome, its arm caught mid-swing.
  metronome: {
    palette: { k: K, ...GOLD, w: '#78350f', W: '#b45309', r: '#ef4444' },
    rows: sym([
      '.......k',
      '......kG',
      '......kG',
      '.....kWk',
      '.....kWG',
      '....kWWG',
      '....kWwG',
      '...kWwwG',
      '...kWwwr',
      '..kWwwww',
      '..kWwwww',
      '.kWwwwww',
      '.kWwwwww',
      'kggggggg',
      'kGGGGGGG',
      '.kkkkkkk',
    ]),
  },
  // TARGET LOCK: a red-and-white roundel with a gold arrow in its heart.
  target_lock: {
    palette: { k: K, ...GOLD, r: '#dc2626', w: '#f8fafc' },
    rows: sym([
      '........',
      '.....kkk',
      '...kkrrr',
      '..krrwww',
      '.krwwwrr',
      '.krwwrrr',
      'krwrrwww',
      'krwrrwwG',
      'krwrrwwG',
      'krwrrwww',
      '.krwwrrr',
      '.krwwwrr',
      '..krrwww',
      '...kkrrr',
      '.....kkk',
      '........',
    ]),
  },
  // CHRONO SYNC: a silver pocket watch, its hands at the top of the hour.
  chrono_sync: {
    palette: { k: K, ...SILVER, f: '#e0f2fe', c: '#0ea5e9' },
    rows: sym([
      '......kk',
      '.....ksS',
      '......kk',
      '....kkkk',
      '...ksSSS',
      '..ksSfff',
      '.ksffffc',
      '.ksfffkc',
      '.ksffffk',
      '.ksfffff',
      '.ksfffff',
      '..ksfffc',
      '...ksSSS',
      '....kkkk',
      '........',
      '........',
    ]),
  },
  // FIRST LIGHT: a sun amulet, gold rays around an amber heart.
  first_light: {
    palette: { k: K, ...GOLD, o: '#f97316', y: '#fde047' },
    rows: sym([
      '.......y',
      '..y....y',
      '...y....',
      '.....kkk',
      '....kGGG',
      '...kGhGG',
      '...kGGoo',
      'yy.kGoyy',
      '...kGoyy',
      '...kgGoo',
      '...kggGG',
      '....kggg',
      '.....kkk',
      '...y....',
      '..y....y',
      '.......y',
    ]),
  },
  // RESONANCE: a small gold bell, its ring spreading out on both sides.
  resonance: {
    palette: { k: K, ...GOLD, v: '#a78bfa' },
    rows: sym([
      '........',
      '.......k',
      '......kG',
      '......kg',
      '.....kGg',
      '....kGgg',
      '.v..kGgg',
      'v.v.kGgg',
      '.v.kGggg',
      '...kGggg',
      '..kGgggg',
      '..kkkkkk',
      '......kh',
      '.......k',
      '........',
      '........',
    ]),
  },
  // HOMECOMING: a compass locket, its needle pointing home.
  homecoming: {
    palette: { k: K, ...GOLD, n: '#1e293b', w: '#f8fafc', r: '#ef4444' },
    rows: sym([
      '......kk',
      '.....kgG',
      '......kk',
      '....kkkk',
      '...kgGGG',
      '..kgGkkk',
      '.kgGknnn',
      '.kGknnnr',
      '.kGknnwr',
      '.kgknnnw',
      '.kgknnnw',
      '.kgGknnn',
      '..kgGkkk',
      '...kgggg',
      '....kkkk',
      '........',
    ]),
  },
  // VANGUARD: a kite shield, gold-rimmed, a silver blade crossing it.
  vanguard: {
    palette: { k: K, ...GOLD, ...SILVER, b: '#1d4ed8', B: '#3b82f6' },
    rows: sym([
      '.......k',
      '......kS',
      '.kkkkkkS',
      '.kGGGGkS',
      '.kGBBBkS',
      '.kGBbbkS',
      '.kGBbbkS',
      '.kGBbbkS',
      '..kGBbkS',
      '..kGBbkS',
      '...kGBkS',
      '...kGBkS',
      '....kGkd',
      '.....kkk',
      '.......k',
      '........',
    ]),
  },
};
