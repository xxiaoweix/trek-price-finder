// One exact model / generation / size / color configuration, nationwide.
import { configKey } from "./filter.mjs";

export function historySeries(history, config, days, now = new Date()) {
  if (history?.schema_version !== 1) return [];
  const threshold = new Date(now.getTime() - (days - 1) * 86400000).toISOString().slice(0, 10);
  const variants = Object.values(history.variants).filter((row) => configKey(row) === config);
  return Object.keys(history.scans).sort().filter((date) => date >= threshold).map((date) => {
    const values = variants.map((row) => row.points[date]).filter((value) => Number.isFinite(value));
    return { date, price: values.length ? Math.min(...values) / 100 : null };
  });
}

export function summarizeSeries(points) {
  const observed = points.filter((point) => point.price !== null);
  if (!observed.length) return null;
  return {
    count: observed.length,
    first: observed[0],
    latest: observed.at(-1),
    lowest: observed.reduce((low, point) => point.price < low.price ? point : low),
  };
}
