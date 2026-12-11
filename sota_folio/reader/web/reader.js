import { makeBook } from './foliate/view.js'

const controls = Object.fromEntries([...document.querySelectorAll('[id]')].map(el => [el.id, el]))
const accepted = new Set(['epub', 'azw3', 'kfx'])
const sizeLimit = 256 * 1024 * 1024
const drawing = controls.reader
const drawerModes = {
    contents: [controls.toc, 'Contents'],
    pages: [controls['pages-panel'], 'Pages'],
    search: [controls['search-panel'], 'Search this book'],
}
let active
let opening = false
let drawerMode = ''
let fontUrl
let lastSaved
let saveTimer
let searchNumber = 0

function status(message = '', error = false) {
    controls.status.textContent = message
    controls.status.hidden = !message
    controls.status.dataset.error = String(error)
}

async function fetchLocal(path, options) {
    const response = await fetch(path, options)
    if (!response.ok) {
        const detail = await response.json().catch(() => null)
        throw new Error(detail?.error || 'The local reader is unavailable. Open it again from Sōta Folio.')
    }
    return response
}

async function fingerprint(file) {
    const hash = await crypto.subtle.digest('SHA-256', await file.arrayBuffer())
    return Array.from(new Uint8Array(hash), byte => byte.toString(16).padStart(2, '0')).join('')
}

function savePosition({ id, location }, keepalive = false) {
    if (!location || (lastSaved?.id === id && lastSaved.location === location)) return
    lastSaved = { id, location }
    fetchLocal(`positions/${id}`, { method: 'POST', body: JSON.stringify(location), keepalive })
        .catch(() => { lastSaved = null })
}

function readingTitle(book, fallback) {
    const title = book.metadata?.title
    return (typeof title === 'string' ? title : title?.en || Object.values(title ?? {}).find(x => typeof x === 'string'))
        || fallback
}

function navigationList(items, links) {
    const list = document.createElement('ol')
    for (const item of items ?? []) {
        const li = document.createElement('li')
        if (item.href) {
            const button = document.createElement('button')
            button.type = 'button'
            button.textContent = item.label
            button.addEventListener('click', () => navigate(item.href))
            li.append(button)
            links.set(item.href, button)
        } else {
            li.append(document.createTextNode(item.label))
        }
        if (item.subitems?.length) li.append(navigationList(item.subitems, links))
        list.append(li)
    }
    return list
}

function showNavigation(book) {
    for (const [element, items, links, message] of [
        [controls.toc, book.toc, active.chapterLinks, 'This book has no contents list.'],
        [controls['page-list'], book.pageList, active.pageLinks, 'This book has no print page links.'],
    ]) {
        if (items?.length) element.replaceChildren(navigationList(items, links))
        else {
            const notice = document.createElement('p')
            notice.textContent = message
            element.replaceChildren(notice)
        }
    }
}

function selectDrawer(mode) {
    drawerMode = mode
    controls.drawer.hidden = !mode
    for (const [name, [panel, title]] of Object.entries(drawerModes)) {
        panel.hidden = mode !== name
        controls[`${name}-button`].setAttribute('aria-expanded', String(mode === name))
        if (mode === name) controls['drawer-title'].textContent = title
    }
    if (mode === 'search') controls.query.focus()
    if (mode === 'pages') controls['jump-percent'].value = controls.progress.value
}

function rotateDrawer(mode) {
    selectDrawer(drawerMode === mode ? '' : mode)
}

function styleReader(view = active?.view) {
    const theme = controls.theme.value
    document.documentElement.dataset.theme = theme
    const size = controls['font-size'].valueAsNumber
    const lines = controls['line-spacing'].valueAsNumber
    controls['size-label'].textContent = `${size} px`
    controls['spacing-label'].textContent = lines.toFixed(2)
    if (!view?.renderer?.setStyles) return
    const style = getComputedStyle(document.documentElement)
    const paper = style.getPropertyValue('--paper')
    const ink = style.getPropertyValue('--ink')
    const font = controls['font-family'].value
    const family = font === 'local' ? 'SotaReaderLocal' : font
    view.renderer.setStyles(`
        ${font === 'local' && fontUrl ? `@font-face { font-family: SotaReaderLocal; src: url("${fontUrl}"); }` : ''}
        html, body { background-color: ${paper} !important; color: ${ink} !important; }
        html { font-size: ${size}px !important; }
        body { font-size: ${size}px !important; line-height: ${lines} !important; }
        :where(p, li, blockquote, figcaption) { line-height: ${lines} !important; }
        ${font === 'book' ? '' : `body, :where(p, li, blockquote, h1, h2, h3, h4, h5, h6, td, th, figcaption) { font-family: ${family} !important; }`}
    `)
}

function reportLocation(session, detail) {
    if (session !== active) return
    controls.progress.value = Math.round(100 * (detail.fraction ?? 0))
    controls.percent.textContent = `${controls.progress.value}%`
    const jump = controls['jump-percent']
    if (document.activeElement !== jump) jump.value = controls.progress.value
    for (const [element, links, item] of [
        [controls.toc, session.chapterLinks, detail.tocItem],
        [controls['page-list'], session.pageLinks, detail.pageItem],
    ]) {
        element.querySelector('[aria-current]')?.removeAttribute('aria-current')
        links.get(item?.href)?.setAttribute('aria-current', 'location')
    }
    session.location = detail.cfi
    clearTimeout(saveTimer)
    saveTimer = setTimeout(() => savePosition(session), 180)
}

function closeActive() {
    if (!active) return
    clearTimeout(saveTimer)
    savePosition(active, true)
    searchNumber += 1
    active.view.close()
    active.view.book?.destroy?.()
    active.view.remove()
    active = null
}

async function openBook(getFile) {
    if (opening) return
    opening = true
    controls['open-button'].disabled = true
    controls['empty-open'].disabled = true
    let view
    let book
    try {
        status('Opening book…')
        const original = await getFile()
        const format = original.name.split('.').at(-1).toLowerCase()
        if (!accepted.has(format)) throw new Error('Choose an EPUB, AZW3, or KFX file.')
        if (original.size > sizeLimit) throw new Error('Choose a book of 256 MiB or less.')
        const id = await fingerprint(original)
        let file = original
        if (format === 'kfx') {
            status('Preparing a local KFX preview…')
            const response = await fetchLocal('kfx', { method: 'POST', body: original })
            file = new File([await response.blob()], 'preview.epub')
        }
        book = await makeBook(file)
        const positionResponse = await fetchLocal(`positions/${id}`).catch(() => null)
        const saved = positionResponse ? (await positionResponse.json()).location : null
        view = document.createElement('foliate-view')
        const session = { id, view, chapterLinks: new Map(), pageLinks: new Map(), location: null }
        view.addEventListener('external-link', event => event.preventDefault())
        view.addEventListener('load', ({ detail }) => detail.doc.addEventListener('keydown', arrowKeys))
        view.addEventListener('relocate', ({ detail }) => reportLocation(session, detail))
        closeActive()
        drawing.append(view)
        controls.empty.hidden = true
        controls.pagination.hidden = false
        await view.open(book)
        active = session
        showNavigation(book)
        styleReader(view)
        await view.init({ lastLocation: saved, showTextStart: true })
        if (!view.renderer.getContents().length) throw new Error('The book has no displayable opening section.')
        const title = readingTitle(book, original.name)
        controls['book-title'].textContent = title
        document.title = `${title} · Sōta Folio`
        controls.progress.value = Math.round(100 * (view.lastLocation?.fraction ?? 0))
        controls.percent.textContent = `${controls.progress.value}%`
        for (const mode of Object.keys(drawerModes)) controls[`${mode}-button`].disabled = false
        controls.query.value = ''
        controls.matches.replaceChildren()
        controls['search-status'].textContent = ''
        selectDrawer('')
        status()
    } catch (error) {
        if (view) {
            if (active?.view === view) active = null
            if (view.renderer) view.close()
            view.remove()
            book?.destroy?.()
        }
        if (!active) {
            controls.empty.hidden = false
            controls.pagination.hidden = true
            controls['book-title'].textContent = ''
            document.title = 'Sōta Folio Reader'
            for (const mode of Object.keys(drawerModes)) controls[`${mode}-button`].disabled = true
            selectDrawer('')
        }
        status(error.message || 'This book could not be opened. Choose a complete, unencrypted copy.', true)
    } finally {
        opening = false
        controls['open-button'].disabled = false
        controls['empty-open'].disabled = false
    }
}

async function navigate(target) {
    if (!active) return
    const moved = await active.view.goTo(target)
    if (!moved) status('This destination could not be opened.', true)
    else if (controls.status.dataset.error === 'true') status()
}

function arrowKeys(event) {
    if (!active || event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey
            || event.target.closest?.('input, select, textarea, button, a, [contenteditable]')
            || !['ArrowLeft', 'ArrowRight'].includes(event.key)) return
    event.preventDefault()
    if (event.key === 'ArrowLeft') active.view.goLeft()
    else active.view.goRight()
}

async function search(event) {
    event.preventDefault()
    const query = controls.query.value.trim()
    if (!active || !query) return
    const session = active
    const number = ++searchNumber
    controls.matches.replaceChildren()
    let count = 0
    const limit = 200
    const label = controls['search-status']
    label.textContent = 'Searching…'
    try {
        for await (const result of session.view.search({ query })) {
            if (number !== searchNumber) return
            if (result?.progress != null) label.textContent = `Searching… ${Math.round(100 * result.progress)}%`
            for (const hit of result?.subitems ?? []) {
                const li = document.createElement('li')
                const button = document.createElement('button')
                button.type = 'button'
                if (result.label) {
                    const chapter = document.createElement('strong')
                    chapter.textContent = result.label
                    button.append(chapter)
                }
                const { pre, match, post } = hit.excerpt
                const highlight = document.createElement('mark')
                highlight.textContent = match
                button.append(pre, highlight, post)
                button.addEventListener('click', () => navigate(hit.cfi))
                li.append(button)
                controls.matches.append(li)
                if (++count === limit) break
            }
            if (count === limit) break
        }
        label.textContent = count === limit ? `Showing the first ${limit} matches.` :
            count === 0 ? 'No matches.' : `${count} ${count === 1 ? 'match' : 'matches'}.`
    } catch {
        if (number === searchNumber) label.textContent = 'This book could not be searched.'
    }
}

for (const name of ['open-button', 'empty-open']) controls[name].onclick = () => controls['book-file'].click()
controls['book-file'].onchange = ({ target }) => {
    const file = target.files[0]
    target.value = ''
    if (file) openBook(() => file)
}
for (const mode of Object.keys(drawerModes)) controls[`${mode}-button`].onclick = () => rotateDrawer(mode)
controls['drawer-close'].onclick = () => selectDrawer('')
controls['search-form'].onsubmit = search
controls['jump-form'].onsubmit = event => {
    event.preventDefault()
    const fraction = controls['jump-percent'].valueAsNumber / 100
    if (active && fraction >= 0 && fraction <= 1) navigate({ fraction })
}
controls.previous.onclick = () => active?.view.prev()
controls.next.onclick = () => active?.view.next()
controls['settings-button'].onclick = () => controls.settings.showModal()
for (const id of ['theme', 'font-family', 'font-size', 'line-spacing']) controls[id].oninput = () => styleReader()
controls['font-file'].onchange = async ({ target }) => {
    const file = target.files[0]
    target.value = ''
    if (!file) return
    const nextUrl = URL.createObjectURL(file)
    try {
        const candidate = new FontFace('SotaReaderLocalCheck', `url("${nextUrl}")`)
        await candidate.load()
    } catch {
        URL.revokeObjectURL(nextUrl)
        status('This font could not be loaded. Choose a TTF, OTF, or WOFF font.', true)
        return
    }
    if (fontUrl) URL.revokeObjectURL(fontUrl)
    fontUrl = nextUrl
    const option = controls['font-family'].querySelector('[value="local"]')
    option.disabled = false
    option.textContent = file.name
    controls['font-family'].value = 'local'
    styleReader()
}

document.addEventListener('keydown', arrowKeys)
window.addEventListener('pagehide', () => { if (active) savePosition(active, true) })
window.addEventListener('dragover', event => {
    if (!event.dataTransfer.types.includes('Files')) return
    event.preventDefault()
    document.body.classList.add('dragging')
})
window.addEventListener('dragleave', event => { if (!event.relatedTarget) document.body.classList.remove('dragging') })
window.addEventListener('drop', event => {
    event.preventDefault()
    document.body.classList.remove('dragging')
    const file = event.dataTransfer.files[0]
    if (file) openBook(() => file)
})

const launch = new URLSearchParams(location.search)
if (launch.has('book')) openBook(async () => {
    const response = await fetchLocal(`books/${encodeURIComponent(launch.get('book'))}`)
    const name = decodeURIComponent(response.headers.get('X-Sota-Book-Name') || '')
    return new File([await response.blob()], name)
})
