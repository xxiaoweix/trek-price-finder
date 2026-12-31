import { test } from "node:test";
import assert from "node:assert/strict";
import { historySeries, summarizeSeries } from "./history.mjs";
const dimensions = { model: "Domane SL 5", generation: "5", size: "ML", color: "Buff Beige" };
test("exact configuration, nationwide minima, no fabricated out-of-stock prices", () => {
  const history = { schema_version: 1, scans: { "2026-12-01": "", "2026-12-08": "", "2026-12-15": "" },
    variants: { a: { ...dimensions, points: { "2026-12-01": 200000, "2026-12-15": 180000 } },
      b: { ...dimensions, points: { "2026-12-15": 190000 } },
      c: { ...dimensions, color: "Black", points: { "2026-12-15": 100 } } } };
  const points = historySeries(history, "Domane SL 5|5|ML|Buff Beige", 30, new Date("2026-12-20"));
  assert.deepEqual(points.map((p) => p.price), [2000, null, 1800]);
  assert.equal(summarizeSeries(points).lowest.price, 1800);
  assert.equal(historySeries(history, "Domane SL 5|5|ML|Buff Beige", 3, new Date("2026-12-20")).length, 0);
});
