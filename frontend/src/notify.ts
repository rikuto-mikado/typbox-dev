import { createContext, useContext } from 'react';

// The bottom-right toasts (App's ToastStack) for components deep inside a
// page: an action that fails says so there rather than in a red line under
// the panel, where it is easy to miss and shifts the layout.

export type Notify = (kind: 'success' | 'error', title: string, message?: string) => void;

export const NotifyContext = createContext<Notify>(() => {});

export const useNotify = () => useContext(NotifyContext);
