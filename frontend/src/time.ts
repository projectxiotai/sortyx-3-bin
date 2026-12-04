export interface CurrentTime {
  time: string;
  date: string;
  istDateKey: string;
}

const IST_TZ = 'Asia/Kolkata';

export function getIstDateKey(now: Date = new Date()): string {
  try {
    return new Intl.DateTimeFormat('en-CA', {
      timeZone: IST_TZ,
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
    }).format(now);
  } catch {
    const utcMs = now.getTime() + now.getTimezoneOffset() * 60_000;
    const ist = new Date(utcMs + 330 * 60_000);
    const y = ist.getFullYear();
    const m = String(ist.getMonth() + 1).padStart(2, '0');
    const d = String(ist.getDate()).padStart(2, '0');
    return `${y}-${m}-${d}`;
  }
}

export function formatCurrentTime(now: Date = new Date()): CurrentTime {
  const timeStr = now.toLocaleTimeString('en-US', {
    hour: 'numeric',
    minute: '2-digit',
    second: '2-digit',
    hour12: true,
    timeZone: IST_TZ,
  });
  const dateStr = now.toLocaleDateString('en-US', {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
    year: 'numeric',
    timeZone: IST_TZ,
  });
  return { time: timeStr, date: dateStr, istDateKey: getIstDateKey(now) };
}

export function startClock(onTick: (t: CurrentTime) => void): () => void {
  const tick = () => onTick(formatCurrentTime());
  tick();
  const id = setInterval(tick, 1000);
  return () => clearInterval(id);
}
