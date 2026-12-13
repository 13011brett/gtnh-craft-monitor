// This fork: the game server's last world backup, in the header
// (server/gcm/serverwatch.py). Hidden when the server has no backups
// folder set, or for a signed-out visitor of a private server.

import { formatDuration, pollEvery, pollFetch } from './util.js';

const REFRESH_MS = 60_000;

function gb(n) {
  return `${(n / 1024 ** 3).toFixed(2)} GB`;
}

async function loadBackup() {
  const el = document.getElementById('serverBackup');
  let data;
  try {
    const res = await pollFetch('/api/server/backup');
    if (!res.ok) throw new Error(String(res.status));
    data = await res.json();
  } catch (e) {
    el.hidden = true;
    return;
  }
  if (!data.configured) {
    el.hidden = true;
    return;
  }
  el.hidden = false;
  el.classList.toggle('server-backup-overdue', Boolean(data.error || data.overdue));
  if (data.error) {
    el.textContent = 'Backup: ?';
    el.title = data.error;
  } else if (!data.count) {
    el.textContent = 'Backup: none';
    el.title = 'No world backups in the folder.';
  } else {
    el.textContent = `Backup ${formatDuration(data.age_seconds)} ago`;
    el.title = `Last world backup ${data.name} (${gb(data.bytes)}), ${data.count} kept (${gb(data.total_bytes)}). `
      + `One every ${formatDuration(data.every_seconds)}${data.overdue ? ': OVERDUE' : ''}.`
      + (data.paused ? ' Nobody is online, so the server skips them until someone joins.' : '');
  }
}

export function setupServerBackup() {
  loadBackup();
  pollEvery(loadBackup, REFRESH_MS);
}
