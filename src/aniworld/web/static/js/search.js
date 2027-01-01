/**
 * search.js - Search and discovery for LankabelTV Web Interface
 */

import API from './api.js';
import { UI, escapeAttr, escapeHtml, coverSrc, showNotification } from './ui.js';
import { Details } from './details.js';

export const Search = {
    elements: {
        searchForm: document.getElementById('searchForm'),
        searchInput: document.getElementById('search-input'),
        searchBtn: document.getElementById('search-btn'),
        resultsContainer: document.getElementById('results-container'),
        shelfGrid: document.getElementById('shelf-grid'),
        shelfTabs: document.querySelectorAll('.shelf-tab'),
        popularNewSections: document.getElementById('popular-new-sections'),
        homeLoading: document.getElementById('home-loading'),
        homeError: document.getElementById('home-error'),
        retryHome: document.getElementById('retry-home'),
        filterSection: document.getElementById('filter-section'),
        sourceFilterSection: document.getElementById('source-filter-section'),
        sourceFilterOptions: document.getElementById('source-filter-options'),
        resultsCount: document.getElementById('results-count')
    },

    currentResults: [],
    currentFilter: 'all',
    currentSourceFilter: 'all',
    currentLangFilter: 'all',
    sourceLabels: {},
    germanSources: {},
    homeData: null,
    currentShelf: 'series',

    init() {
        const filterBtns = document.querySelectorAll('.filter-btn:not(.lang-btn)');
        filterBtns.forEach(btn => {
            btn.addEventListener('click', () => {
                filterBtns.forEach(b => {
                    b.classList.remove('active');
                    b.setAttribute('aria-pressed', 'false');
                });
                btn.classList.add('active');
                btn.setAttribute('aria-pressed', 'true');
                this.currentFilter = btn.dataset.filter;
                this.applyFilter();
            });
        });

        const langBtns = document.querySelectorAll('.lang-btn');
        langBtns.forEach(btn => {
            btn.addEventListener('click', () => {
                langBtns.forEach(b => {
                    b.classList.remove('active');
                    b.setAttribute('aria-pressed', 'false');
                });
                btn.classList.add('active');
                btn.setAttribute('aria-pressed', 'true');
                this.currentLangFilter = btn.dataset.lang;
                this.applyFilter();
            });
        });

        this.elements.shelfTabs.forEach(tab => {
            tab.addEventListener('click', () => {
                if (tab.dataset.shelf === this.currentShelf) return;
                this.currentShelf = tab.dataset.shelf;
                this.elements.shelfTabs.forEach(t => {
                    const isActive = t === tab;
                    t.classList.toggle('active', isActive);
                    t.setAttribute('aria-selected', String(isActive));
                });
                this.renderShelf();
            });
        });

        if (this.elements.retryHome) {
            this.elements.retryHome.addEventListener('click', () => {
                this.loadPopularAndNewAnime();
            });
        }
    },

    renderShelf() {
        const grid = this.elements.shelfGrid;
        if (!grid || !this.homeData) return;
        grid.innerHTML = '';

        if (this.currentShelf === 'series') {
            (this.homeData.series || []).slice(0, 12).forEach(ep => {
                grid.appendChild(this.createStoEpisodeCard(ep));
            });
        } else if (this.currentShelf === 'anime') {
            (this.homeData.anime || []).slice(0, 12).forEach(anime => {
                grid.appendChild(this.createHomeAnimeCard(anime));
            });
        } else if (this.currentShelf === 'german') {
            (this.homeData.german || []).slice(0, 12).forEach(movie => {
                grid.appendChild(this.createMovieCard(movie, 'streamcloud'));
            });
        } else if (this.currentShelf === 'filmpalast') {
            (this.homeData.filmpalast || []).slice(0, 12).forEach(movie => {
                grid.appendChild(this.createMovieCard(movie, 'filmpalast'));
            });
        } else {
            (this.homeData.movies || []).slice(0, 12).forEach(movie => {
                grid.appendChild(this.createMovieCard(movie));
            });
        }
    },

    async performSearch() {
        const input = this.elements.searchInput;
        const button = this.elements.searchBtn;
        if (!input || !button) return;

        if (button.disabled) return;

        const query = input.value.trim();
        if (!query) {
            UI.showHomeContent();
            if (this.elements.filterSection) this.elements.filterSection.style.display = 'none';
            if (this.elements.sourceFilterSection) this.elements.sourceFilterSection.style.display = 'none';
            return;
        }

        this.currentFilter = 'all';
        this.currentSourceFilter = 'all';
        this.currentLangFilter = 'all';
        document.querySelectorAll('.filter-btn:not(.lang-btn)').forEach(button => {
            const isAll = button.dataset.filter === 'all';
            button.classList.toggle('active', isAll);
            button.setAttribute('aria-pressed', String(isAll));
        });
        document.querySelectorAll('.lang-btn').forEach(button => {
            const isAll = button.dataset.lang === 'all';
            button.classList.toggle('active', isAll);
            button.setAttribute('aria-pressed', String(isAll));
        });

        UI.showLoadingState();
        if (this.elements.filterSection) this.elements.filterSection.style.display = 'none';
        if (this.elements.sourceFilterSection) this.elements.sourceFilterSection.style.display = 'none';
        button.disabled = true;
        button.setAttribute('aria-busy', 'true');
        button.textContent = 'Searching…';

        try {
            // One query, every registered source — the backend searches
            // them all in parallel, so no source has to be picked up front.
            const data = await API.search(query);
            if (!data) return;
            if (data.success) {
                this.currentResults = data.results || [];
                if (Array.isArray(data.sources)) {
                    this.sourceLabels = {};
                    this.germanSources = {};
                    data.sources.forEach(s => {
                        this.sourceLabels[s.key] = s.label;
                        this.germanSources[s.key] = !!s.german;
                    });
                }
                this.applyFilter();
                if (this.elements.filterSection) this.elements.filterSection.style.display = 'flex';
            } else {
                showNotification(data.error || 'Search failed', 'error');
                UI.showEmptyState();
            }
        } catch (error) {
            console.error('Search error:', error);
            showNotification('Search failed. Please try again.', 'error');
            UI.showEmptyState();
        } finally {
            button.disabled = false;
            button.removeAttribute('aria-busy');
            button.textContent = 'Search';
            UI.hideLoadingState();
        }
    },

    displaySearchResults(results) {
        if (!results || results.length === 0) {
            UI.showEmptyState();
            if (this.elements.resultsCount) this.elements.resultsCount.textContent = 'No results';
            return;
        }

        this.elements.resultsContainer.innerHTML = '';
        results.forEach(anime => {
            this.elements.resultsContainer.appendChild(this.createAnimeCard(anime));
        });

        if (this.elements.resultsCount) {
            this.elements.resultsCount.textContent = results.length === 1 ? '1 result' : `${results.length} results`;
        }
        UI.showResultsSection();
    },

    applyFilter() {
        let filtered = this.currentResults;
        if (this.currentFilter === 'series') {
            filtered = filtered.filter(result => result.media_type !== 'movie');
        } else if (this.currentFilter === 'movies') {
            filtered = filtered.filter(result => result.media_type === 'movie');
        }
        if (this.currentSourceFilter !== 'all') {
            filtered = filtered.filter(result => (result.site || 'aniworld.to') === this.currentSourceFilter);
        }
        if (this.currentLangFilter !== 'all') {
            const wantGerman = this.currentLangFilter === 'german';
            filtered = filtered.filter(result =>
                this.isGermanSite(result.site) === wantGerman
            );
        }
        this.renderSourceFilters();
        this.displaySearchResults(filtered);
    },

    /** True when the given result site is a German source (per backend registry). */
    isGermanSite(site) {
        const key = site || 'aniworld.to';
        if (key in this.germanSources) return this.germanSources[key];
        return this.fallbackGermanSources().has(key);
    },

    fallbackGermanSources() {
        return new Set(['aniworld.to', 's.to', 'megakino', 'streamcloud', 'filmpalast']);
    },

    /**
     * Render one filter chip per REGISTERED source, always — regardless of
     * whether it contributed results to the current search. Sources without
     * results still show up (count 0) so every provider stays selectable.
     * Registry order is kept stable; leftover sites found in the results are
     * appended, so new providers show up automatically.
     */
    renderSourceFilters() {
        const section = this.elements.sourceFilterSection;
        const container = this.elements.sourceFilterOptions;
        if (!section || !container) return;

        const counts = new Map();
        this.currentResults.forEach(result => {
            const site = result.site || 'aniworld.to';
            counts.set(site, (counts.get(site) || 0) + 1);
        });

        container.innerHTML = '';
        const registryKeys = Object.keys(this.sourceLabels);
        const extraKeys = [...counts.keys()].filter(key => !registryKeys.includes(key)).sort();
        if (registryKeys.length === 0 && extraKeys.length === 0) {
            // Nothing known to filter — hide the whole row.
            section.style.display = 'none';
            this.currentSourceFilter = 'all';
            return;
        }
        section.style.display = 'flex';

        const makeChip = (key, label, count, isActive) => {
            const chip = document.createElement('button');
            chip.type = 'button';
            chip.className = 'source-chip' + (isActive ? ' active' : '');
            chip.dataset.source = key;
            chip.setAttribute('aria-pressed', String(isActive));
            const countHtml = count === null ? '' : ` <span class="source-chip-count">${count}</span>`;
            const deHtml = key !== 'all' && this.isGermanSite(key)
                ? ' <span class="source-chip-de" title="German audio or subtitles">DE</span>'
                : '';
            chip.innerHTML = `${escapeHtml(label)}${deHtml}${countHtml}`;
            chip.addEventListener('click', () => {
                this.currentSourceFilter = key;
                this.applyFilter();
            });
            return chip;
        };

        container.appendChild(
            makeChip('all', 'All sources', this.currentResults.length, this.currentSourceFilter === 'all')
        );
        // All registered sources first (stable), then any leftover sites.
        const ordered = [...registryKeys, ...extraKeys];
        ordered.forEach(key => {
            const label = this.sourceLabels[key] || this.fallbackSourceLabel(key);
            container.appendChild(makeChip(key, label, counts.get(key) || 0, this.currentSourceFilter === key));
        });
    },

    fallbackSourceLabel(site) {
        const labels = {
            'aniworld.to': 'AniWorld',
            's.to': 'S.to',
            megakino: 'MegaKino',
            streamcloud: 'StreamCloud',
            filmpalast: 'Filmpalast',
            sweetfox: 'SweetFox',
            cinelite: 'CineLite',
            cinejoy: 'Cinejoy'
        };
        return labels[site] || site;
    },

    createAnimeCard(anime) {
        const card = document.createElement('article');
        card.className = 'anime-card';

        let coverUrl = '';
        if (anime.cover) {
            coverUrl = anime.cover;
            if (!coverUrl.startsWith('http')) {
                const baseUrl = anime.base_url
                    || (anime.site === 's.to' ? 'https://serienstream.to'
                        : ['sweetfox', 'cinelite', 'cinejoy'].includes(anime.site) ? ''
                        : anime.site === 'megakino' ? 'https://megakino23.com'
                        : 'https://aniworld.to');
                if (coverUrl.startsWith('//')) coverUrl = 'https:' + coverUrl;
                else if (coverUrl.startsWith('/')) coverUrl = baseUrl + coverUrl;
                else coverUrl = baseUrl + '/' + coverUrl;
            }
            coverUrl = coverUrl.replace('150x225', '220x330');
        }
        coverUrl = coverSrc(coverUrl);

        const isMovie = anime.media_type === 'movie';
        const sourceLabel = this.sourceLabels[anime.site] || this.fallbackSourceLabel(anime.site);
        const typeLabel = isMovie ? 'Movie' : 'Series';
        const deBadge = this.isGermanSite(anime.site)
            ? '<span class="de-badge" title="German audio or subtitles available">DE</span>'
            : '';

        card.innerHTML = `
            <div class="anime-card-poster">
                ${coverUrl
                    ? `<img src="${coverUrl}" alt="${escapeAttr(anime.title)} poster" width="220" height="330" loading="lazy">`
                    : `<div class="no-poster" aria-hidden="true"><i class="fas fa-film"></i></div>`}
            </div>
            <div class="anime-card-content">
                <div class="anime-card-meta">
                    <span class="site-badge ${escapeHtml(anime.site || 'aniworld.to').replace('.', '-')}">${sourceLabel}</span>
                    ${deBadge}
                    ${anime.is_uhd ? `<span class="uhd-badge" title="4K available">4K</span>` : ''}
                    ${anime.release_date ? `<span class="release-date">${escapeHtml(anime.release_date)}</span>` : ''}
                    ${anime.rating ? `<span class="card-rating" title="Rating"><i class="fas fa-star" aria-hidden="true"></i> ${parseFloat(anime.rating).toFixed(1)}</span>` : ''}
                </div>
                <h3 class="anime-title">${escapeHtml(anime.title)}</h3>
                <p class="anime-info">${typeLabel}</p>
                <div class="anime-actions">
                    <button class="download-btn button button--secondary" type="button">
                        <span class="btn-text">Choose episodes</span>
                        <span class="spinner btn-loader" aria-hidden="true" hidden></span>
                    </button>
                </div>
            </div>
        `;

        this.attachImageFallback(card.querySelector('.anime-card-poster'), coverUrl);

        const downloadBtn = card.querySelector('.download-btn');
        if (downloadBtn) {
            downloadBtn.setAttribute('aria-label', `Choose episodes for ${anime.title}`);
            downloadBtn.addEventListener('click', (event) => {
                event.stopPropagation();
                const button = event.currentTarget;
                if (button.classList.contains('loading')) return;

                if (window.showDownloadModal) {
                    button.classList.add('loading');
                    button.disabled = true;
                    const text = button.querySelector('.btn-text');
                    const loader = button.querySelector('.btn-loader');
                    if (text) text.hidden = true;
                    if (loader) loader.hidden = false;
                    window.showDownloadModal(anime.title, 'Series', anime.url);
                }
            });
        }

        // Clicking the card itself opens the title details modal (IMDb/Netflix style).
        card.addEventListener('click', () => {
            Details.show(this.buildDetailsItem(anime, coverUrl));
        });
        card.setAttribute('tabindex', '0');
        card.setAttribute('role', 'button');
        card.setAttribute('aria-label', `${anime.title} – open details`);
        card.addEventListener('keydown', (event) => {
            if (event.key === 'Enter' || event.key === ' ') {
                event.preventDefault();
                Details.show(this.buildDetailsItem(anime, coverUrl));
            }
        });

        return card;
    },

    /** Build the payload for the details modal from a search result. */
    buildDetailsItem(anime, coverUrl) {
        const year = String(anime.year ?? anime.release_date ?? '').match(/\d{4}/);
        return {
            title: anime.title,
            lookupTitle: anime.name || anime.title,
            url: anime.url,
            media_type: anime.media_type === 'movie' ? 'movie' : 'tv',
            year: year ? year[0] : null,
            cover: coverUrl || '',
            rating: anime.rating || null,
            description: anime.description || '',
            site: anime.site || ''
        };
    },

    async loadPopularAndNewAnime() {
        if (this.elements.homeLoading) this.elements.homeLoading.style.display = 'block';
        if (this.elements.homeError) this.elements.homeError.style.display = 'none';
        if (this.elements.popularNewSections) this.elements.popularNewSections.style.display = 'none';

        try {
            const data = await API.getPopularNew();
            if (data.success) {
                this.homeData = data;
                this.renderShelf();
                this.elements.popularNewSections.style.display = 'block';
                UI.showHomeContent();
            } else {
                throw new Error(data.error || 'The shelves did not load');
            }
        } catch (error) {
            console.error('Failed to load popular/new anime:', error);
            if (this.elements.homeError) this.elements.homeError.style.display = 'grid';
        } finally {
            if (this.elements.homeLoading) this.elements.homeLoading.style.display = 'none';
        }
    },

    shortenTitle(title, maxLength = 38) {
        const clean = String(title || '').replace(/\s+/g, ' ').trim();
        if (clean.length <= maxLength) return clean;
        const cut = clean.slice(0, maxLength);
        const lastSpace = cut.lastIndexOf(' ');
        return `${lastSpace > maxLength * 0.6 ? cut.slice(0, lastSpace) : cut}…`;
    },

    attachImageFallback(container, coverUrl) {
        if (!container || !coverUrl) return;
        const image = container.querySelector('img');
        if (!image) return;

        const replaceImage = () => {
            if (image.dataset.fallbackApplied) return;
            image.dataset.fallbackApplied = 'true';
            image.remove();
            const fallback = document.createElement('span');
            fallback.className = 'no-poster';
            fallback.setAttribute('aria-hidden', 'true');
            fallback.innerHTML = '<i class="fas fa-film"></i>';
            container.appendChild(fallback);
        };

        image.addEventListener('error', replaceImage, {once: true});
        if (image.complete && image.naturalWidth === 0) replaceImage();
    },

    createHomeAnimeCard(anime) {
        const card = document.createElement('a');
        card.className = 'home-anime-card';
        const fullTitle = String(anime.name || anime.title || '');
        const shortTitle = this.shortenTitle(fullTitle);
        const seriesUrl = anime.link
            ? `https://aniworld.to/anime/${anime.link}`
            : anime.url || '#';
        card.href = seriesUrl;
        card.title = fullTitle;
        const coverUrl = coverSrc(
            typeof anime.cover === 'string' ? anime.cover.replace('_150x225.png', '_220x330.png') : ''
        );

        card.innerHTML = `
            <span class="home-anime-cover">
                ${coverUrl
                    ? `<img src="${escapeAttr(coverUrl)}" alt="${escapeAttr(fullTitle)} poster" width="220" height="330" loading="lazy">`
                    : `<span class="no-poster" aria-hidden="true"><i class="fas fa-film"></i></span>`}
            </span>
            <span class="home-anime-title">${escapeHtml(shortTitle)}</span>
        `;

        this.attachImageFallback(card.querySelector('.home-anime-cover'), coverUrl);

        card.setAttribute('aria-label', `${fullTitle} – open details`);
        card.addEventListener('click', (event) => {
            event.preventDefault();
            Details.show({
                title: fullTitle,
                lookupTitle: fullTitle,
                url: seriesUrl,
                media_type: 'tv',
                year: null,
                cover: coverUrl,
                rating: anime.rating || null,
                description: anime.description || '',
                site: 'aniworld.to'
            });
        });
        return card;
    },

    createStoEpisodeCard(ep) {
        const card = document.createElement('a');
        card.className = 'home-anime-card sto-episode-card';
        const fullTitle = String(ep.name || '');
        const badge = `S${String(ep.season ?? 0).padStart(2, '0')}E${String(ep.episode ?? 0).padStart(2, '0')}`;
        card.href = ep.series_url || '#';
        card.title = `${fullTitle} – ${badge}${ep.date ? ' · ' + ep.date : ''}`;
        const coverUrl = coverSrc(typeof ep.cover === 'string' ? ep.cover : '');

        card.innerHTML = `
            <span class="home-anime-cover">
                ${coverUrl
                    ? `<img src="${escapeAttr(coverUrl)}" alt="${escapeAttr(fullTitle)} poster" width="220" height="330" loading="lazy">`
                    : `<span class="no-poster" aria-hidden="true"><i class="fas fa-film"></i></span>`}
                <span class="sto-episode-badge">${escapeHtml(badge)}</span>
            </span>
            <span class="home-anime-title">${escapeHtml(this.shortenTitle(fullTitle))}</span>
            <span class="sto-episode-meta">
                ${ep.date ? `<span class="sto-episode-date">${escapeHtml(ep.date)}</span>` : ''}
            </span>
        `;

        this.attachImageFallback(card.querySelector('.home-anime-cover'), coverUrl);

        card.setAttribute('aria-label', `${fullTitle} ${badge} – open details`);
        card.addEventListener('click', (event) => {
            event.preventDefault();
            if (!ep.series_url) return;
            Details.show({
                title: fullTitle,
                lookupTitle: fullTitle,
                url: ep.series_url,
                media_type: 'tv',
                year: null,
                cover: coverUrl,
                rating: null,
                description: ep.date ? `New episode ${badge}${ep.date ? ' · ' + ep.date : ''}` : '',
                site: 's.to'
            });
        });
        return card;
    },

    createMovieCard(movie, site = 'megakino') {
        const card = document.createElement('a');
        card.className = 'home-anime-card movie-card';
        const fullTitle = String(movie.name || movie.title || '');
        const year = movie.year ? String(movie.year) : '';
        card.href = movie.url || '#';
        card.title = year ? `${fullTitle} (${year})` : fullTitle;
        const coverUrl = coverSrc(typeof movie.cover === 'string' ? movie.cover : '');

        card.innerHTML = `
            <span class="home-anime-cover">
                ${coverUrl
                    ? `<img src="${escapeAttr(coverUrl)}" alt="${escapeAttr(fullTitle)} poster" width="220" height="330" loading="lazy">`
                    : `<span class="no-poster" aria-hidden="true"><i class="fas fa-film"></i></span>`}
            </span>
            <span class="home-anime-title">${escapeHtml(this.shortenTitle(fullTitle))}</span>
            <span class="sto-episode-meta">
                ${year ? `<span class="sto-episode-date">${escapeHtml(year)}</span>` : ''}
            </span>
        `;

        this.attachImageFallback(card.querySelector('.home-anime-cover'), coverUrl);

        card.setAttribute('aria-label', `${fullTitle}${year ? ' ' + year : ''} – open details`);
        card.addEventListener('click', (event) => {
            event.preventDefault();
            if (!movie.url) return;
            Details.show({
                title: fullTitle,
                lookupTitle: fullTitle,
                url: movie.url,
                media_type: 'movie',
                year: year || null,
                cover: coverUrl,
                rating: movie.rating || null,
                description: movie.description || '',
                site: site
            });
        });
        return card;
    }
};

Search.init();
