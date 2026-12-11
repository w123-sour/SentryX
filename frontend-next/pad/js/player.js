/**
 * 娱乐点播播放器 —— 对齐 DialogueOut.client_action（MediaAction）
 * type: play | pause | resume | next | set_volume | standby
 * 播放地址来自 GET /media/{id}/playback（受控短期授权 /stream URL）；
 * 进度按 PUT /media/{id}/progress {playback_session_id, position_seconds, sequence} 每 5 秒上报。
 */
import { searchMedia, getPlayback, reportProgress } from './api.js';

export function createPlayer({ onBubble }) {
    const $ = id => document.getElementById(id);
    const modal = $('player-modal');
    const video = $('player-video');
    const statusEl = $('player-status');
    const toggleBtn = $('player-toggle');
    const volumeInp = $('player-volume');

    let catalog = [];
    let current = null;         // {mediaId, meta}
    let session = null;         // playback_session_id
    let sequence = 0;
    let progressTimer = null;

    function showStatus(text) { statusEl.textContent = text; statusEl.hidden = !text; }

    async function ensureCatalog() {
        if (catalog.length) return catalog;
        try {
            const page = await searchMedia({ limit: 100 });
            catalog = page.items || [];
        } catch { catalog = []; }
        return catalog;
    }

    async function open(mediaId) {
        modal.hidden = false;
        $('player-title').textContent = '正在准备…';
        $('player-meta').textContent = '';
        showStatus('正在为您找节目…');
        stopProgress();
        current = { mediaId, meta: null };
        const list = await ensureCatalog();
        const meta = list.find(m => m.media_id === mediaId) || null;
        current.meta = meta;
        let grant = null;
        try { grant = await getPlayback(mediaId); }
        catch (e) {
            showStatus(e.status === 404 || e.status === 403
                ? '这段暂时播不了，要换一段吗？'
                : '节目服务暂时不可用，要换一段吗？');
            $('player-title').textContent = meta?.title || '暂时播不了';
            return;
        }
        if (current?.mediaId !== mediaId) return; // 已切换
        if (!grant?.playback_url) {
            showStatus('这段暂时播不了，要换一段吗？');
            return;
        }
        session = grant.playback_session_id;
        sequence = 0;
        video.src = grant.playback_url;
        video.currentTime = 0;
        // 对话域点播目录与 services 片库可能不同步（后端待对齐）：查不到元数据时友好兜底，不显示裸 ID
        $('player-title').textContent = meta?.title || '为您点播的节目';
        $('player-meta').textContent = meta
            ? [meta.genre, meta.era, formatDuration(meta.duration_seconds)].filter(Boolean).join(' · ')
            : '节目信息待同步';
        showStatus('');
        try {
            await video.play();
            startProgress();
        } catch {
            showStatus('点一下「播放」就能看啦～');
        }
        syncToggle();
    }

    function close() {
        stopProgress();
        try { video.pause(); } catch { /* 已结束 */ }
        video.removeAttribute('src');
        video.load();
        modal.hidden = true;
        current = null;
        session = null;
    }

    function startProgress() {
        stopProgress();
        progressTimer = setInterval(() => {
            if (!current || !session || video.paused || video.ended) return;
            sequence += 1;
            reportProgress(current.mediaId, {
                playback_session_id: session,
                position_seconds: Math.round(video.currentTime * 10) / 10,
                sequence,
            }).catch(() => { /* 上报失败不打断播放 */ });
        }, 5000);
    }
    function stopProgress() {
        if (progressTimer) { clearInterval(progressTimer); progressTimer = null; }
    }

    async function next() {
        const list = await ensureCatalog();
        if (!list.length) { showStatus('片库暂时连不上，稍后再试试'); return; }
        const sameType = current?.meta
            ? list.filter(m => m.media_type === current.meta.media_type)
            : list;
        const pool = sameType.length ? sameType : list;
        if (pool.length <= 1 && current) {
            onBubble?.('就这一个节目啦，先看着，想看别的随时叫我～');
            return;
        }
        const idx = pool.findIndex(m => m.media_id === current?.mediaId);
        const nextItem = pool[(idx + 1) % pool.length];
        onBubble?.(`好的，换一个～为您播放《${nextItem.title}》`);
        open(nextItem.media_id);
    }

    function syncToggle() {
        toggleBtn.textContent = video.paused ? '▶ 播放' : '⏸ 暂停';
    }

    /** DialogueOut.client_action 分发 */
    function handleAction(action) {
        if (!action?.type) return;
        switch (action.type) {
            case 'play':
                if (action.media_id) open(action.media_id);
                break;
            case 'pause':
                if (!modal.hidden) { video.pause(); syncToggle(); }
                break;
            case 'resume':
                if (!modal.hidden) { video.play().then(syncToggle).catch(() => showStatus('点一下「播放」就能继续～')); }
                break;
            case 'next':
                if (!modal.hidden) next();
                break;
            case 'set_volume': {
                if (typeof action.volume === 'number') {
                    const v = action.volume > 1 ? action.volume / 100 : action.volume;
                    video.volume = Math.max(0, Math.min(1, v));
                    volumeInp.value = Math.round(video.volume * 100);
                }
                break;
            }
            case 'standby':
                close();
                break;
        }
    }

    // ---------- 控件 ----------
    toggleBtn.addEventListener('click', () => {
        if (video.paused) video.play().then(() => { showStatus(''); startProgress(); syncToggle(); }).catch(() => showStatus('这段暂时播不了，要换一段吗？'));
        else video.pause();
        syncToggle();
    });
    $('player-next').addEventListener('click', next);
    $('player-close').addEventListener('click', close);
    volumeInp.addEventListener('input', () => { video.volume = Number(volumeInp.value) / 100; });
    video.addEventListener('play', syncToggle);
    video.addEventListener('pause', syncToggle);
    video.addEventListener('error', () => { if (!modal.hidden && current) showStatus('这段暂时播不了，要换一段吗？'); });

    // ---------- 片库浏览（触屏入口，语音点播之外的兜底） ----------
    const browser = $('browser-modal');
    const listEl = $('browser-list');
    let browserType = '';

    async function openBrowser() {
        browser.hidden = false;
        await renderBrowser();
    }
    async function renderBrowser() {
        listEl.innerHTML = '<div class="browser-empty">正在找节目…</div>';
        try {
            const page = await searchMedia({ media_type: browserType || undefined, q: $('browser-q').value.trim() || undefined, limit: 50 });
            const items = page.items || [];
            catalog = items.length ? items : catalog;
            if (!items.length) {
                listEl.innerHTML = '<div class="browser-empty">没有找到节目，换个说法试试～</div>';
                return;
            }
            listEl.innerHTML = '';
            for (const m of items) {
                const card = document.createElement('button');
                card.className = 'media-card';
                card.innerHTML = `
                    <span class="media-ico">${m.media_type === 'opera' ? '🎭' : '🎬'}</span>
                    <span class="media-info">
                        <span class="media-title"></span>
                        <span class="media-meta"></span>
                    </span>
                    <span class="media-play">▶</span>`;
                card.querySelector('.media-title').textContent = m.title;
                card.querySelector('.media-meta').textContent = [m.media_type === 'opera' ? '戏曲' : '电影', m.genre, m.era, formatDuration(m.duration_seconds)].filter(Boolean).join(' · ');
                card.addEventListener('click', () => {
                    browser.hidden = true;
                    open(m.media_id);
                });
                listEl.append(card);
            }
        } catch {
            listEl.innerHTML = '<div class="browser-empty">片库暂时连不上，稍后再试试</div>';
        }
    }
    $('browser-close').addEventListener('click', () => { browser.hidden = true; });
    $('browser-search-btn').addEventListener('click', renderBrowser);
    $('browser-q').addEventListener('keydown', e => { if (e.key === 'Enter') renderBrowser(); });
    document.querySelectorAll('[data-browser-type]').forEach(btn => {
        btn.addEventListener('click', () => {
            browserType = btn.dataset.browserType;
            document.querySelectorAll('[data-browser-type]').forEach(b => b.classList.toggle('active', b === btn));
            renderBrowser();
        });
    });

    return { open, close, handleAction, openBrowser, get isOpen() { return !modal.hidden; } };
}

function formatDuration(sec) {
    if (!sec) return null;
    const m = Math.floor(sec / 60), s = sec % 60;
    return m ? `${m}分${s ? s + '秒' : ''}` : `${s}秒`;
}