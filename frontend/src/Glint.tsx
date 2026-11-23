import React from 'react';

/** A small four-pointed sparkle, for calendar days. */
export const Glint: React.FC<{ className?: string }> = ({ className }) => (
  <svg viewBox="-5 -5 10 10" className={className} fill="currentColor" aria-hidden="true">
    <path d="M0-5Q0 0 5 0Q0 0 0 5Q0 0-5 0Q0 0 0-5Z" />
  </svg>
);
