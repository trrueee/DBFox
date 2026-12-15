/** Preserve DECIMAL and wide integers as strings when crossing JSON. */
export type Cell = string | number | boolean | null;

/** A page from one immutable result. Offsets are zero-based. */
export interface DataPage {
  id: string;
  columns: { name: string; type: string }[];
  rows: Cell[][];
  total: number;
  offset: number;
}
