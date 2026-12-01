// Top Games tab. Loaded before app.js, which calls loadTop and noteFinishedDownloadsForTop.

const TOP_OPTIONS_SHOWN = 6;
// Fixed for the page's life, so coming back to the consoles reuses the images already fetched.
const TOP_IMAGE_VERSION = Date.now();
let topSystem = null;
let topGames = [];
let topRestoring = false;
let topRequest = 0;
let topFinishedDownloads = null;
const topSearches = new Map();

function topIsVisible() {
    return document.getElementById('top-content').style.display !== 'none';
}

function topRanksMarked(state) {
    return Array.from(document.querySelectorAll(`.top-game.${state}`)).map(row => Number(row.dataset.rank));
}

function topFileName(option) {
    return option.name.split('/').pop();
}

// Scroll and open rows are kept per console, so other tabs, back and reload all return to them.
function saveTopPlace(fromScroll = false) {
    if (topRestoring || !topIsVisible()) return;
    const list = document.querySelector('#top-content .top-list, #top-content .platform-grid');
    if (!list) return;
    let scroll = window.scrollY;
    // On a phone the tabs are above the list: scrolling up to reach them is not a new place.
    if (fromScroll && list.getBoundingClientRect().top > 0) {
        scroll = loadTopPlace(topSystem).scroll || 0;
    }
    sessionStorage.setItem('topPlace:' + (topSystem || ''), JSON.stringify({ scroll: scroll, open: topRanksMarked('open'), expanded: topRanksMarked('expanded') }));
}

function loadTopPlace(system) {
    try {
        return JSON.parse(sessionStorage.getItem('topPlace:' + (system || ''))) || {};
    } catch (error) {
        return {};
    }
}

let topScrollTimer = null;
window.addEventListener('scroll', function() {
    clearTimeout(topScrollTimer);
    topScrollTimer = setTimeout(() => saveTopPlace(true), 150);
}, { passive: true });

// keepPage: the current list stays usable until the new one replaces its rows.
async function loadTop(system, keepPage = false) {
    const container = document.getElementById('top-content');
    const request = ++topRequest;
    // A slow answer must not replace a page the user has since moved to.
    const superseded = () => request !== topRequest || !topIsVisible();
    if (!keepPage) {
        topRestoring = true;
        topSystem = null;
        container.innerHTML = '<div class="loading">⏳ ' + t('web_loading_games') + '</div>';
    }
    if (!Object.keys(translations).length) await loadTranslations();
    try {
        // On keepPage the choices here are newer than the settings being read.
        if (system && !keepPage) await loadSavedFilters();
        const response = await fetch(system ? '/api/top/' + encodeURIComponent(system) : '/api/top');
        if (superseded()) return;
        if (system && response.status === 404) {
            localStorage.removeItem('topLastSystem');
            window.history.replaceState({ tab: 'top' }, '', '/top');
            return loadTop(null);
        }
        const data = await response.json();
        if (superseded()) return;
        if (!data.success) throw new Error(data.error);
        if (system) renderTopGames(data, keepPage);
        else renderTopSystems(data);
    } catch (error) {
        if (superseded()) return;
        const message = `${t('web_error')}: ${escapeHtml(error.message)}`;
        if (keepPage) {
            showToast(message, 'error');
            return;
        }
        container.innerHTML = `<button class="back-btn" data-top-systems>← ${t('web_top_all_systems')}</button><p style="color:red;">${message}</p>`;
        topRestoring = false;
    }
}

// The web game list reads region choices its own way (getGameRegions): same rule here.
function topRegionAllowed(option) {
    const regions = getGameRegions(topFileName(option));
    const anyChosen = mode => regions.some(region => regionFilters.get(region) === mode);
    const hasIncludes = Array.from(regionFilters.values()).includes('include');
    return (!hasIncludes || anyChosen('include')) && !anyChosen('exclude');
}

function showTopRegionChoices() {
    document.querySelectorAll('#top-content .region-btn').forEach(button => {
        const mode = regionFilters.get(button.dataset.region);
        button.classList.toggle('active', mode === 'include');
        button.classList.toggle('excluded', mode === 'exclude');
    });
}

// Called once the choice is saved: the server applies it to the list too.
function topRegionFiltersChanged() {
    topSearches.clear();
    if (!topSystem || !topIsVisible()) return;
    showTopRegionChoices();
    loadTop(topSystem, true);
}

function restoreTopScroll(place) {
    requestAnimationFrame(() => {
        window.scrollTo(0, place.scroll || 0);
        topRestoring = false;
    });
}

function renderTopSystems(data) {
    const container = document.getElementById('top-content');
    localStorage.removeItem('topLastSystem');
    if (!data.systems.length) {
        container.innerHTML = `<p>${t('web_top_no_lists')}</p>`;
        topRestoring = false;
        return;
    }
    container.innerHTML = `
        <h2 class="platform-page-heading"><span>${t('web_top_choose_system')}</span></h2>
        <p class="top-credit">${escapeHtml(t('web_top_credit', data.built))}</p>
        <div class="platform-grid">
            ${data.systems.map(system => `
                <div class="platform-card top-system" data-top-system="${escapeHtml(system.folder)}" role="button" tabindex="0" aria-label="${escapeHtml(system.name)}">
                    <div class="platform-card-art">
                        <img src="/api/image/${encodeURIComponent(system.platform)}?v=${TOP_IMAGE_VERSION}"
                             alt="${escapeHtml(system.name)}"
                             onerror="this.src='/api/image/default?v=${TOP_IMAGE_VERSION}'">
                    </div>
                    <h3>${escapeHtml(system.name)}</h3>
                </div>`).join('')}
        </div>`;
    restoreTopScroll(loadTopPlace(null));
}

function topChip(game) {
    if (game.owned === 'owned') return `<span class="top-chip top-chip-owned">${t('web_top_owned')}</span>`;
    if (game.owned === 'downloaded') return `<span class="top-chip top-chip-downloaded">${t('web_top_downloaded')}</span>`;
    if (!game.in_catalog) return `<span class="top-chip top-chip-missing">${t('web_top_not_found')}</span>`;
    return '';
}

function renderTopGames(data, keepPage) {
    const container = document.getElementById('top-content');
    const rows = data.games.map(game => `
        <div class="top-game${game.in_catalog ? '' : ' top-game-missing'}" data-rank="${game.rank}">
            <button class="top-row" aria-expanded="false">
                <span class="top-rank">${game.rank}</span>
                <span class="top-title">${escapeHtml(game.title)}<small>${[game.year, game.score.toFixed(2)].filter(Boolean).join(' · ')}</small></span>
                <span class="top-chip-slot">${topChip(game)}</span>
            </button>
            <div class="top-options"></div>
        </div>`).join('');
    const list = keepPage && container.querySelector('.top-list');
    if (list) {
        // Rows opened or scrolling done while this loaded count; the region buttons keep their focus.
        saveTopPlace();
        topRestoring = true;
        list.innerHTML = rows;
    } else {
        container.innerHTML = `
            <button class="back-btn" data-top-systems>← ${t('web_top_all_systems')}</button>
            <h2 class="platform-page-heading"><span>${escapeHtml(data.name)}</span></h2>
            <p class="top-credit">${escapeHtml(t('web_top_credit', data.built))}</p>
            <div class="filter-section">
                <div class="filter-row">
                    <span class="filter-label">${t('web_filter_region')}:</span>
                    ${regionFilterButtons()}
                </div>
            </div>
            <div class="top-list">${rows}</div>`;
        showTopRegionChoices();
    }
    topSystem = data.folder;
    topGames = data.games;
    topGames.forEach(game => { game.options = game.options.filter(topRegionAllowed); });
    localStorage.setItem('topLastSystem', data.folder);
    const place = loadTopPlace(data.folder);
    (place.open || []).forEach(rank => toggleTopGame(rank, true, (place.expanded || []).includes(rank)));
    restoreTopScroll(place);
}

function renderTopOptions(options, rank, expanded) {
    return options.map((option, index) => `
        <div class="top-option"${index >= TOP_OPTIONS_SHOWN && !expanded ? ' hidden' : ''}>
            <span class="top-option-name">${escapeHtml(topFileName(option))}<small>${escapeHtml([option.source, option.size].filter(Boolean).join(' · '))}</small></span>
            <div class="download-btn-group">
                <button class="download-btn" data-top-rank="${rank}" data-top-option="${index}" data-top-mode="now" title="${t('web_download')} (now)">⬇️</button>
                <button class="download-btn" data-top-rank="${rank}" data-top-option="${index}" data-top-mode="queue" title="${t('web_download')} (queue)" style="background: #e0e0e0; color: #333;">➕</button>
            </div>
        </div>`).join('')
        + (options.length > TOP_OPTIONS_SHOWN && !expanded
            ? `<button class="top-more" data-top-more>${t('web_top_show_all', options.length)}</button>`
            : '');
}

async function toggleTopGame(rank, open, expanded = false) {
    const row = document.querySelector(`.top-game[data-rank="${rank}"]`);
    const game = topGames[rank - 1];
    if (!row || !game) return;
    const isOpen = open ?? !row.classList.contains('open');
    row.classList.toggle('open', isOpen);
    row.classList.toggle('expanded', expanded || row.classList.contains('expanded'));
    row.querySelector('.top-row').setAttribute('aria-expanded', String(isOpen));
    const area = row.querySelector('.top-options');
    if (!isOpen || (area.childElementCount && !area.querySelector('.top-note-failed'))) return;
    if (game.options.length) {
        area.innerHTML = renderTopOptions(game.options, rank, expanded);
    } else if (game.in_catalog) {
        area.innerHTML = `<p class="top-note">${t('web_top_unavailable')}</p>`;
    } else {
        // Not matched by name: offer what a search on this console finds.
        area.innerHTML = '<div class="loading">⏳</div>';
        try {
            const searchKey = topSystem + '/' + game.title;
            if (!topSearches.has(searchKey)) {
                const response = await fetch(`/api/top/${encodeURIComponent(topSystem)}?search=${encodeURIComponent(game.title)}`);
                const data = await response.json();
                if (!data.success) throw new Error(data.error);
                topSearches.set(searchKey, data.options);
            }
            game.options = topSearches.get(searchKey).filter(topRegionAllowed);
            area.innerHTML = game.options.length
                ? `<p class="top-note">${t('web_top_closest')}</p>` + renderTopOptions(game.options, rank, expanded)
                : `<p class="top-note">${t('web_top_nothing_close')}</p>`;
        } catch (error) {
            area.innerHTML = `<p class="top-note top-note-failed">${t('web_error')}: ${escapeHtml(error.message)}</p>`;
        }
    }
}

// A retry keeps its history row, and a download from the device was never tracked here: compare them all.
function noteFinishedDownloadsForTop(history) {
    const finished = history
        .filter(entry => ['Download_OK', 'Completed'].includes(entry.status))
        .map(entry => `${entry.platform}_${entry.game_name}_${entry.timestamp}`).join();
    if (finished === topFinishedDownloads) return;
    const previous = topFinishedDownloads;
    topFinishedDownloads = finished;
    if (previous !== null) refreshTopChips(previous);
}

// After a download finishes the chips change, nothing else moves.
async function refreshTopChips(previous) {
    if (!topSystem || !topIsVisible()) return;
    const folder = topSystem;
    try {
        const response = await fetch('/api/top/' + encodeURIComponent(folder));
        const data = await response.json();
        if (!data.success) throw new Error(data.error);
        if (folder !== topSystem) return;
        data.games.forEach(game => {
            const slot = document.querySelector(`.top-game[data-rank="${game.rank}"] .top-chip-slot`);
            if (slot) slot.innerHTML = topChip(game);
        });
    } catch (error) {
        topFinishedDownloads = previous;
        console.error('Top games refresh failed:', error);
    }
}

document.getElementById('top-content').addEventListener('keydown', function(keyEvent) {
    const system = keyEvent.target.closest('[data-top-system]');
    if (system && (keyEvent.key === 'Enter' || keyEvent.key === ' ')) {
        keyEvent.preventDefault();
        system.click();
    }
});

document.getElementById('top-content').addEventListener('click', function(clickEvent) {
    const target = clickEvent.target;
    const system = target.closest('[data-top-system]');
    const systems = target.closest('[data-top-systems]');
    const download = target.closest('[data-top-option]');
    const more = target.closest('[data-top-more]');
    const row = target.closest('.top-row');
    if (system) {
        saveTopPlace();
        window.history.pushState({ tab: 'top', system: system.dataset.topSystem }, '', '/top/' + encodeURIComponent(system.dataset.topSystem));
        loadTop(system.dataset.topSystem);
    } else if (systems) {
        saveTopPlace(true);
        window.history.pushState({ tab: 'top' }, '', '/top');
        loadTop(null);
    } else if (download) {
        const option = topGames[download.dataset.topRank - 1].options[download.dataset.topOption];
        downloadGame(option.platform, option.name, -1, download.dataset.topMode);
    } else if (more) {
        more.parentElement.querySelectorAll('.top-option[hidden]').forEach(item => { item.hidden = false; });
        more.closest('.top-game').classList.add('expanded');
        more.remove();
        saveTopPlace();
    } else if (row) {
        toggleTopGame(Number(row.parentElement.dataset.rank));
        saveTopPlace();
    }
});
