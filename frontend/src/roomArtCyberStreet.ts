// MY ROOM art pack: STREET FINDS, brought home: plastic crates, a stall
// stool and a string of lanterns.
// Recolourable parts use the S slots (roomPaint.ts): a = lantern colour,
// b = plastic, m = metal casing.
import { box, C, S, type Art } from './roomPaint';

export const CYBER_STREET_ART: Record<string, Art> = {
  cyber_stall_stool: (p) => {
    p.rect(0, 1, 8, 2, S.b);
    p.rect(0, 1, 8, 1, S.b3);
    p.rect(1, 3, 1, 5, S.b2);
    p.rect(6, 3, 1, 5, S.b2);
    p.rect(2, 5, 4, 1, S.b2);
  },
  cyber_crates: (p) => {
    for (const [x, y, w, h] of [
      [0, 8, 9, 8],
      [8, 9, 8, 7],
      [3, 1, 9, 7],
    ] as const) {
      box(p, x, y, w, h, S.b, S.b2);
      p.rect(x + 1, y + 1, w - 2, 1, S.b3);
      for (let i = 1; i < w - 1; i++) p.px(x + i, y + Math.round((i / (w - 1)) * (h - 1)), S.b2);
    }
  },
  cyber_lantern_string: (p, { on, night }) => {
    const lit = on || night;
    for (let x = 0; x < 32; x++) p.px(x, 1 + Math.round(Math.sin((x / 32) * Math.PI) * 1.5), C.ink3);
    for (let x = 2; x < 32; x += 6) {
      const y = 2 + Math.round(Math.sin((x / 32) * Math.PI) * 1.5);
      p.rect(x, y, 3, 4, lit ? (x % 12 === 2 ? S.a3 : C.red) : x % 12 === 2 ? S.a2 : C.red2);
      p.rect(x, y + 4, 3, 1, C.ink2);
    }
  },
};
