export type DiffLineType = "same" | "add" | "del" | "hunk";

export interface DiffRow {
  type: DiffLineType;
  line: string;
  oldNum?: number;
  newNum?: number;
}

export interface DiffResult {
  rows: DiffRow[];
  added: number;
  removed: number;
  unchanged: number;
}

/**
 * True LCS-based unified line diff with old/new line numbers.
 * Falls back to a safe prefix/suffix + linear diff when input exceeds maxMatrix
 * so large artifacts stay snappy without locking the main thread.
 */
export function computeLineDiff(prevText: string, nextText: string): DiffResult {
  const a = prevText.split("\n");
  const b = nextText.split("\n");
  const m = a.length;
  const n = b.length;

  // Trim common prefix & suffix first to shrink the DP table dramatically
  let prefix = 0;
  while (prefix < m && prefix < n && a[prefix] === b[prefix]) {
    prefix += 1;
  }

  let suffix = 0;
  while (
    suffix < m - prefix &&
    suffix < n - prefix &&
    a[m - 1 - suffix] === b[n - 1 - suffix]
  ) {
    suffix += 1;
  }

  const midA = a.slice(prefix, m - suffix);
  const midB = b.slice(prefix, n - suffix);
  const rows: DiffRow[] = [];
  let added = 0;
  let removed = 0;
  let unchanged = 0;

  for (let i = 0; i < prefix; i += 1) {
    rows.push({ type: "same", line: a[i], oldNum: i + 1, newNum: i + 1 });
    unchanged += 1;
  }

  const maxCells = 400_000;
  if (midA.length * midB.length <= maxCells) {
    const mm = midA.length;
    const nn = midB.length;
    const dp: Int32Array[] = Array.from({ length: mm + 1 }, () => new Int32Array(nn + 1));

    for (let i = mm - 1; i >= 0; i -= 1) {
      const row = dp[i];
      const nextRow = dp[i + 1];
      for (let j = nn - 1; j >= 0; j -= 1) {
        if (midA[i] === midB[j]) {
          row[j] = nextRow[j + 1] + 1;
        } else {
          row[j] = nextRow[j] >= row[j + 1] ? nextRow[j] : row[j + 1];
        }
      }
    }

    let i = 0;
    let j = 0;
    while (i < mm && j < nn) {
      if (midA[i] === midB[j]) {
        rows.push({
          type: "same",
          line: midA[i],
          oldNum: prefix + i + 1,
          newNum: prefix + j + 1,
        });
        unchanged += 1;
        i += 1;
        j += 1;
      } else if (dp[i + 1][j] >= dp[i][j + 1]) {
        rows.push({ type: "del", line: midA[i], oldNum: prefix + i + 1 });
        removed += 1;
        i += 1;
      } else {
        rows.push({ type: "add", line: midB[j], newNum: prefix + j + 1 });
        added += 1;
        j += 1;
      }
    }
    while (i < mm) {
      rows.push({ type: "del", line: midA[i], oldNum: prefix + i + 1 });
      removed += 1;
      i += 1;
    }
    while (j < nn) {
      rows.push({ type: "add", line: midB[j], newNum: prefix + j + 1 });
      added += 1;
      j += 1;
    }
  } else {
    // Fallback for very large JSON payloads
    for (let i = 0; i < midA.length; i += 1) {
      rows.push({ type: "del", line: midA[i], oldNum: prefix + i + 1 });
      removed += 1;
    }
    for (let j = 0; j < midB.length; j += 1) {
      rows.push({ type: "add", line: midB[j], newNum: prefix + j + 1 });
      added += 1;
    }
  }

  for (let s = 0; s < suffix; s += 1) {
    const oldIdx = m - suffix + s;
    const newIdx = n - suffix + s;
    rows.push({ type: "same", line: a[oldIdx], oldNum: oldIdx + 1, newNum: newIdx + 1 });
    unchanged += 1;
  }

  return { rows, added, removed, unchanged };
}

/** Filters unchanged lines down to ±contextLines around each edit block. */
export function collapseDiffContext(rows: DiffRow[], contextLines = 3): DiffRow[] {
  const keep = new Uint8Array(rows.length);
  for (let i = 0; i < rows.length; i += 1) {
    if (rows[i].type === "add" || rows[i].type === "del") {
      const start = Math.max(0, i - contextLines);
      const end = Math.min(rows.length - 1, i + contextLines);
      for (let k = start; k <= end; k += 1) keep[k] = 1;
    }
  }

  const out: DiffRow[] = [];
  let skipping = false;
  let skippedCount = 0;
  for (let i = 0; i < rows.length; i += 1) {
    if (keep[i]) {
      if (skipping && skippedCount > 0) {
        out.push({ type: "hunk", line: `⋯ 已折叠 ${skippedCount} 行未变更内容 ⋯` });
        skipping = false;
        skippedCount = 0;
      }
      out.push(rows[i]);
    } else {
      skipping = true;
      skippedCount += 1;
    }
  }
  if (skipping && skippedCount > 0) {
    out.push({ type: "hunk", line: `⋯ 已折叠 ${skippedCount} 行未变更内容 ⋯` });
  }
  return out;
}
