import { createContext } from 'react';

export const SourceContext = createContext<{
  id: string;
  count: number;
  open: () => void;
} | null>(null);
