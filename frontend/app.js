const AUTHOR_PALETTE = ['--author-1','--author-2','--author-3','--author-4','--author-5','--author-6'];
const cssVar = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

const authorColorCache = new Map();
function authorColor(email) {
  if (authorColorCache.has(email)) return authorColorCache.get(email);
  let hash = 0;
  for (const c of email) hash = (hash * 31 + c.charCodeAt(0)) >>> 0;
  const color = cssVar(AUTHOR_PALETTE[hash % AUTHOR_PALETTE.length]);
  authorColorCache.set(email, color);
  return color;
}

function basename(path) { return path.split('/').pop(); }

let state = { repoId: null, churn: [], selectedPath: null, pollHandle: null };

const el = (id) => document.getElementById(id);

const API_KEY_STORAGE = 'git-analytics-api-key';
el('api-key').value = localStorage.getItem(API_KEY_STORAGE) || '';
el('api-key').addEventListener('change', (e) => {
  localStorage.setItem(API_KEY_STORAGE, e.target.value.trim());
});

function authHeaders() {
  const key = el('api-key').value.trim();
  return key ? { 'X-API-Key': key } : {};
}

async function api(path) {
  const res = await fetch(path, { headers: authHeaders() });
  if (!res.ok) {
    if (res.status === 401) {
      setStatus('401 — this backend requires an API key, enter one above', 'failed');
    }
    throw new Error(`${res.status} ${await res.text()}`);
  }
  return res.json();
}

async function loadRepoList() {
  const repos = await api('/repos');
  const sel = el('repo-select');
  sel.innerHTML = '<option value="">— saved repos —</option>';
  for (const r of repos) {
    const opt = document.createElement('option');
    opt.value = r.id;
    opt.textContent = `${r.name} (${r.status}${r.total_commits ? ', ' + r.total_commits + ' commits' : ''})`;
    sel.appendChild(opt);
  }
}

el('refresh-btn').addEventListener('click', loadRepoList);

el('ingest-btn').addEventListener('click', async () => {
  const url = el('repo-url').value.trim();
  if (!url) return;
  el('ingest-btn').disabled = true;
  try {
    const repo = await fetch('/repos', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...authHeaders() },
      body: JSON.stringify({ url }),
    }).then(r => r.json());
    await loadRepoList();
    el('repo-select').value = repo.id;
    watchRepo(repo.id);
  } finally {
    el('ingest-btn').disabled = false;
  }
});

el('repo-select').addEventListener('change', (e) => {
  if (e.target.value) watchRepo(parseInt(e.target.value, 10));
});

function setStatus(text, cls) {
  const line = el('status-line');
  line.className = cls || '';
  line.innerHTML = cls === 'ready' || cls === 'failed'
    ? `<span class="dot"></span>${text}`
    : `<span class="dot"></span>${text}`;
}

function watchRepo(repoId) {
  state.repoId = repoId;
  if (state.pollHandle) clearInterval(state.pollHandle);
  el('app-body').style.display = 'none';

  const poll = async () => {
    const repo = await api(`/repos/${repoId}`);
    if (repo.status === 'ready') {
      clearInterval(state.pollHandle);
      setStatus(`ready — ${repo.total_commits} commits on ${repo.default_branch}`, 'ready');
      onRepoReady(repoId);
    } else if (repo.status === 'failed') {
      clearInterval(state.pollHandle);
      setStatus(`failed — ${repo.error_message || 'unknown error'}`, 'failed');
    } else {
      setStatus(`${repo.status}…`, '');
    }
  };
  poll();
  state.pollHandle = setInterval(poll, 2000);
}

async function onRepoReady(repoId) {
  el('app-body').style.display = 'block';
  const churn = await api(`/repos/${repoId}/churn/top?limit=15`);
  state.churn = churn;
  renderChurn(churn);
  if (churn.length) selectFile(churn[0].path);
  loadBusFactor();
}

function renderChurn(rows) {
  const max = Math.max(...rows.map(r => r.total_churn), 1);
  const container = el('churn-list');
  container.innerHTML = '';
  for (const r of rows) {
    const row = document.createElement('div');
    row.className = 'churn-row';
    const addPct = (r.total_additions / max) * 100;
    const delPct = (r.total_deletions / max) * 100;
    row.innerHTML = `
      <div class="meta">
        <span class="path" data-path="${r.path}">${r.path}</span>
        <span>${r.commit_count} commits · ${r.distinct_authors} authors</span>
      </div>
      <div class="churn-bar-track">
        <div class="churn-bar-add" style="width:${addPct}%"></div>
        <div class="churn-bar-del" style="width:${delPct}%"></div>
      </div>`;
    row.addEventListener('click', () => selectFile(r.path));
    container.appendChild(row);
  }
}

function selectFile(path) {
  state.selectedPath = path;
  document.querySelectorAll('.churn-row .path').forEach(elm => {
    elm.classList.toggle('selected', elm.dataset.path === path);
  });
  el('graph-file-context').textContent = path;
  el('drift-file-context').textContent = path;
  loadCochange(path);
  loadDrift(path);
}

async function loadCochange(path) {
  const container = el('graph-container');
  const neighbors = await api(`/repos/${state.repoId}/cochange?path=${encodeURIComponent(path)}&limit=15`);
  if (!neighbors.length) {
    container.innerHTML = '<div class="empty-state">No co-change neighbors above the support threshold for this file.</div>';
    return;
  }
  renderGraph(container, path, neighbors);
}

function renderGraph(container, centerPath, neighbors) {
  container.innerHTML = '';
  const width = container.clientWidth || 1064;
  const height = 460;

  const svg = d3.select(container).append('svg').attr('width', width).attr('height', height);

  const liftExtent = d3.extent(neighbors, d => d.lift);
  const opacityScale = d3.scaleLinear().domain(liftExtent).range([0.25, 0.95]).clamp(true);
  const widthScale = d3.scaleSqrt().domain(d3.extent(neighbors, d => d.pair_count)).range([1, 5]);
  const radiusScale = d3.scaleSqrt().domain(d3.extent(neighbors, d => d.pair_count)).range([5, 15]);

  const centerNode = { id: centerPath, isCenter: true };
  const nodes = [centerNode, ...neighbors.map(n => ({ id: n.other_file_path, ...n }))];
  const links = neighbors.map(n => ({ source: centerPath, target: n.other_file_path, ...n }));

  const sim = d3.forceSimulation(nodes)
    .force('link', d3.forceLink(links).id(d => d.id).distance(d => 210 - 110 * opacityScale(d.lift)))
    .force('charge', d3.forceManyBody().strength(-160))
    .force('center', d3.forceCenter(width / 2, height / 2))
    .force('collide', d3.forceCollide(d => (d.isCenter ? 26 : radiusScale(d.pair_count) + 14)));

  const link = svg.append('g').selectAll('line')
    .data(links).join('line')
    .attr('class', 'graph-edge')
    .attr('stroke-width', d => widthScale(d.pair_count))
    .attr('stroke-opacity', d => opacityScale(d.lift));

  const node = svg.append('g').selectAll('circle')
    .data(nodes).join('circle')
    .attr('r', d => d.isCenter ? 20 : radiusScale(d.pair_count))
    .attr('fill', d => d.isCenter ? cssVar('--churn') : cssVar('--cochange'))
    .attr('fill-opacity', d => d.isCenter ? 1 : 0.85)
    .call(d3.drag()
      .on('start', (event, d) => { if (!event.active) sim.alphaTarget(0.3).restart(); d.fx = d.x; d.fy = d.y; })
      .on('drag', (event, d) => { d.fx = event.x; d.fy = event.y; })
      .on('end', (event, d) => { if (!event.active) sim.alphaTarget(0); d.fx = null; d.fy = null; }));

  node.append('title').text(d => d.isCenter ? d.id : `${d.id}\nlift ${d.lift.toFixed(1)} · ${d.pair_count} shared commits`);

  const label = svg.append('g').selectAll('text')
    .data(nodes).join('text')
    .attr('class', d => 'node-label' + (d.isCenter ? ' center' : ''))
    .text(d => basename(d.id))
    .attr('text-anchor', 'middle')
    .attr('dy', d => d.isCenter ? -28 : -radiusScale(d.pair_count) - 6);

  sim.on('tick', () => {
    link.attr('x1', d => d.source.x).attr('y1', d => d.source.y)
        .attr('x2', d => d.target.x).attr('y2', d => d.target.y);
    node.attr('cx', d => d.x).attr('cy', d => d.y);
    label.attr('x', d => d.x).attr('y', d => d.y);
  });
}

async function loadDrift(path) {
  const container = el('strata-container');
  const periods = await api(`/repos/${state.repoId}/ownership/drift?path=${encodeURIComponent(path)}&bucket=quarter`);
  if (!periods.length) {
    container.innerHTML = '<div class="empty-state">Not enough history to show drift for this file.</div>';
    return;
  }
  const strip = document.createElement('div');
  strip.className = 'strata-strip';
  const seenAuthors = new Map();
  for (const p of periods) {
    const color = authorColor(p.author_email);
    seenAuthors.set(p.author_email, { name: p.author_name, color });
    const seg = document.createElement('div');
    seg.className = 'strata-seg';
    seg.style.flex = '1';
    seg.style.background = color;
    const qLabel = new Date(p.period).toLocaleDateString('en-US', { year: 'numeric', month: 'short' });
    seg.innerHTML = `<div class="tip">${qLabel} · ${p.author_name} (${(p.share * 100).toFixed(0)}%, ${p.commit_count}/${p.period_total})</div>`;
    strip.appendChild(seg);
  }
  const legend = document.createElement('div');
  legend.className = 'strata-legend';
  for (const [email, info] of seenAuthors) {
    legend.innerHTML += `<span><span class="swatch" style="background:${info.color}"></span>${info.name}</span>`;
  }
  container.innerHTML = '';
  container.appendChild(strip);
  container.appendChild(legend);
}

el('threshold-slider').addEventListener('input', (e) => {
  el('threshold-value').textContent = e.target.value;
});
el('threshold-slider').addEventListener('change', loadBusFactor);

async function loadBusFactor() {
  if (!state.repoId) return;
  const threshold = parseFloat(el('threshold-slider').value);
  const rows = await api(`/repos/${state.repoId}/ownership/bus-factor?threshold=${threshold}&limit=30`);
  const container = el('bus-factor-container');
  if (!rows.length) {
    container.innerHTML = '<div class="empty-state">No files cross this ownership-share threshold.</div>';
    return;
  }
  const table = document.createElement('table');
  table.className = 'bus';
  table.innerHTML = `<thead><tr><th>File</th><th>Owner</th><th>Share</th><th>Commits</th></tr></thead>`;
  const tbody = document.createElement('tbody');
  for (const r of rows) {
    const tr = document.createElement('tr');
    tr.innerHTML = `
      <td class="path">${r.path}</td>
      <td>${r.author_name}</td>
      <td><span class="share-pill">${(r.share * 100).toFixed(0)}%</span></td>
      <td>${r.commit_count}/${r.total_commits}</td>`;
    tr.addEventListener('click', () => selectFile(r.path));
    tbody.appendChild(tr);
  }
  table.appendChild(tbody);
  container.innerHTML = '';
  container.appendChild(table);
}

loadRepoList();