import { useMemo, useState, type ReactNode } from "react";

// Click a column header to sort a table by it (again to reverse). Numbers sort as numbers, text as text, and empty
// values (NA, –) always go last.

type Dir = "asc" | "desc";

const asNumber = (v: unknown): number | null => {
  if (typeof v === "number") return Number.isFinite(v) ? v : null;
  if (typeof v !== "string") return null;
  const s = v.trim().replace(/,/g, "").replace(/%$/, "");
  if (s === "" || !/^[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?$/.test(s)) return null;
  return Number(s);
};
const isEmpty = (v: unknown) => v === null || v === undefined || v === "" || v === "NA" || v === "–" || (typeof v === "number" && Number.isNaN(v));

export function compareValues(a: unknown, b: unknown): number {
  const na = asNumber(a), nb = asNumber(b);
  if (na !== null && nb !== null) return na - nb;
  return String(a).localeCompare(String(b), undefined, { numeric: true, sensitivity: "base" });
}

const byKey = (r: unknown, k: string) => (r as Record<string, unknown>)[k];

export function useSort<T>(rows: T[], get: (row: T, key: string) => unknown = byKey,
  initial?: { key: string; dir: Dir }) {
  const [sort, setSort] = useState<{ key: string; dir: Dir } | null>(initial ?? null);
  const sorted = useMemo(() => {
    if (!sort) return rows;
    const full = rows.filter((r) => !isEmpty(get(r, sort.key)));
    const empty = rows.filter((r) => isEmpty(get(r, sort.key)));
    full.sort((a, b) => compareValues(get(a, sort.key), get(b, sort.key)) * (sort.dir === "asc" ? 1 : -1));
    return full.concat(empty);
  }, [rows, sort, get]);

  const th = (key: string, label: ReactNode, opts: { num?: boolean; title?: string; firstDir?: Dir } = {}) => {
    const active = sort?.key === key;
    const onClick = () => setSort(active ? { key, dir: sort!.dir === "asc" ? "desc" : "asc" } : { key, dir: opts.firstDir ?? (opts.num ? "desc" : "asc") });
    return (
      <th key={key} className={`sortable${opts.num ? " num" : ""}`} onClick={onClick} title={opts.title ?? "Click to sort"}
        aria-sort={active ? (sort!.dir === "asc" ? "ascending" : "descending") : "none"}>
        {label}<span className="sort-arrow">{active ? (sort!.dir === "asc" ? " ▲" : " ▼") : " ↕"}</span>
      </th>
    );
  };
  return { sorted, th, sort, setSort };
}
