import * as vscode from 'vscode';
import * as path from 'path';
import { execFile } from 'child_process';
import { KvistCore, type CoreCommand } from '../../../tui/ink/core';
import { sessionOp } from '../../../tui/ink/session';
import { runConfig } from './configRunner';
import { BinaryResolver } from './binaryResolver';
import { signInToCloud } from './cloudSignIn';
import { splitEnvironment } from './environment';
import { pickWorkspaceFiles } from './filePicker';
import type { JournalEvent } from '../../../tui/ink/protocol';
import { findProvider } from './messages';
import type { ConfigInfo, ProviderInfo, SessionInfo, ToHost, ToWebview } from './messages';

// The newest events of a session: enough for well over a hundred turns of a typical run.
const HISTORY_LIMIT = 1000;

// The provider ids offered on first run, in order: config_info.py's curated "built-in six".
// The other ~35 manual-tier vendors and custom endpoints stay
// reachable later through Settings once the panel is actually running.
const FIRST_RUN_PROVIDERS = ['openai', 'anthropic', 'deepseek', 'openrouter', 'omniroute', 'freeflow', 'chatgpt', 'claude-agent'];
// Enough for a Python traceback, the usual last words of a crashed core.
const STDERR_TAIL = 4000;

export class KvistChatView implements vscode.WebviewViewProvider {
    static readonly viewType = 'kvist.chat';

    // The surface this instance draws on: the sidebar view, or an editor tab for the page.
    private webview: vscode.Webview | undefined;
    private describe: (title: string) => void = () => {};
    private core: KvistCore | undefined;
    // Only this panel's first core opens a new session; a core started again (after a crash,
    // a changed environment) goes on with the conversation already on the screen.
    private launched = false;
    private panel: vscode.WebviewPanel | undefined;
    private screenPanel: vscode.WebviewPanel | undefined;
    private ready = false;
    private queued: ToWebview[] = [];
    private readonly binaryResolver: BinaryResolver;

    constructor(private readonly context: vscode.ExtensionContext, private readonly page = false) {
        this.binaryResolver = new BinaryResolver(context);
    }

    resolveWebviewView(view: vscode.WebviewView): void {
        this.attach(view.webview, (title) => { view.description = title || undefined; }, view.onDidDispose);
    }

    // The same chat in an editor tab, with a core of its own like the JetBrains page.
    static openPage(context: vscode.ExtensionContext, existing: KvistChatView | undefined): KvistChatView {
        if (existing?.webview) {
            existing.panel?.reveal();
            return existing;
        }
        const chat = new KvistChatView(context, true);
        const panel = vscode.window.createWebviewPanel('kvist.page', 'Kvist', vscode.ViewColumn.Active,
            { enableScripts: true, retainContextWhenHidden: true, localResourceRoots: [vscode.Uri.joinPath(context.extensionUri, 'out'), vscode.Uri.joinPath(context.extensionUri, 'resources')] });
        panel.iconPath = vscode.Uri.joinPath(context.extensionUri, 'resources', 'kvist.svg');
        chat.panel = panel;
        chat.attach(panel.webview, (title) => { panel.title = title ? `Kvist | ${title}` : 'Kvist'; }, panel.onDidDispose);
        return chat;
    }

    private attach(webview: vscode.Webview, describe: (title: string) => void, onDispose: vscode.Event<void>): void {
        this.webview = webview;
        this.describe = describe;
        this.ready = false;
        this.launched = false;
        const media = vscode.Uri.joinPath(this.context.extensionUri, 'out');
        const resources = vscode.Uri.joinPath(this.context.extensionUri, 'resources');
        webview.options = { enableScripts: true, localResourceRoots: [media, resources] };
        webview.html = this.html(webview, media, resources);
        webview.onDidReceiveMessage((message: ToHost) => void this.onMessage(message));
        onDispose(() => {
            this.webview = undefined;
            void this.core?.stop();
            this.core = undefined;
        });
    }

    // Focusing may be what creates the view, whose script has not started listening yet.
    async invoke(message: Extract<ToWebview, { type: 'invoke' | 'showSettings' }>): Promise<void> {
        await vscode.commands.executeCommand(`${KvistChatView.viewType}.focus`);
        if (this.ready) {
            this.post(message);
        } else {
            this.queued.push(message);
        }
    }

    dispose(): void {
        this.screenPanel?.dispose();
        this.panel?.dispose();
        void this.core?.stop();
    }

    private post(message: ToWebview): void {
        void this.webview?.postMessage(message);
    }

    private async onMessage(message: ToHost): Promise<void> {
        switch (message.type) {
            case 'ready':
                this.ready = true;
                this.queued.splice(0).forEach((queued) => this.post(queued));
                return this.checkAndStart();
            case 'setProvider':
                return this.setProvider(message.provider, message.apiKey, message.model);
            case 'listModels':
                return this.listModels(message.provider, message.apiKey);
            case 'submit':
                return this.submit(message.text);
            case 'command':
                return this.send(() => this.core?.sendCommand(message.name, message.args));
            case 'respond':
                return this.core?.respond(message.requestId, message.answer, message.remember);
            case 'cancel':
                return this.send(() => this.core?.cancel());
            case 'pause':
                return this.send(() => this.core?.pause());
            case 'stopBtw':
                return this.send(() => this.core?.stopBtw(message.btwId));
            case 'relaunch':
                return this.workElsewhere(message.machine, message.host, message.folder);
            case 'takeover':
                return this.send(() => this.core?.takeOver());
            case 'stopHelper':
                return this.send(() => this.core?.stopHelper(message.agentId));
            case 'undoRemembered':
                return this.send(() => this.core?.undoRemembered(message.lineId));
            case 'pickFiles':
                return this.post({ type: 'attached', paths: await pickWorkspaceFiles() });
            case 'getEnvironment':
                return this.post({ type: 'environment', env: this.environment() });
            case 'setEnvironment':
                return this.applyEnvironment(message.env);
            case 'getConfig':
                return this.sendConfig();
            case 'sessionTitle':
                this.describe(message.title);
                return;
            case 'getSessions':
                return this.sendSessions();
            case 'getHistory':
                return this.sendHistory(message.name);
            case 'openFile':
                return this.openFile(message.path, message.line);
            case 'openScreen':
                return this.openScreen(message.url);
            case 'openLink':
                await vscode.env.openExternal(vscode.Uri.parse(message.url));
                return;
            case 'cloudSignIn':
                return this.signInToCloud();
        }
    }

    // A new message is the moment the person wants the core back, so a stopped one is started
    // again here instead of asking for a window reload; the conversation is in its session on disk.
    private async submit(text: string): Promise<void> {
        if (!this.core?.running) {
            this.core = undefined;
            await this.checkAndStart();
        }
        this.send(() => this.core?.send(text));
    }

    private send(action: () => void): void {
        if (!this.core?.running) {
            this.post({ type: 'fault', message: 'The Kvist core is not running; sending a message starts it again. / Ядро Kvist не запущено; отправь сообщение, чтобы запустить его снова.' });
            return;
        }
        try {
            action();
        } catch (error) {
            this.post({ type: 'fault', message: error instanceof Error ? error.message : String(error) });
        }
    }

    private coreCommand(): CoreCommand | undefined {
        const binaryPath = this.binaryResolver.resolveBinaryPath();
        if (!binaryPath) {
            this.post({ type: 'fault', message: 'Kvist binary was not found. Set "kvist.binaryPath" or build the extension with the bundled core.' });
            return undefined;
        }
        const error = this.binaryResolver.validateBinary(binaryPath);
        if (error) {
            this.post({ type: 'fault', message: `Failed to start Kvist: ${error}` });
            return undefined;
        }
        // With a server named, the core this panel starts is the ssh proxy to the one running there;
        // the open folder is then only where the process starts.
        const settings = vscode.workspace.getConfiguration('kvist');
        const machine = settings.get<string>('remote.machine', '').trim();
        const host = settings.get<string>('remote.host', '').trim();
        const folder = settings.get<string>('remote.workspace', '').trim();
        // A saved machine carries its own key and port; the binary looks it up where it was saved (this computer).
        if (machine) {
            return { command: binaryPath, prefixArgs: ['--machine', machine, ...(folder ? ['--remote-workspace', folder] : [])] };
        }
        if (host && folder) {
            return { command: binaryPath, prefixArgs: ['--remote', host, '--remote-workspace', folder] };
        }
        // The sessions are this computer's only here; with a server named they are the server's and
        // the operations must go through the proxy above.
        const session = this.binaryResolver.resolveSessionPath();
        return { command: binaryPath, prefixArgs: [], ...(session ? { session: { command: session, prefixArgs: [] } } : {}) };
    }

    private workspacePath(): string | undefined {
        const folder = vscode.workspace.workspaceFolders?.[0];
        if (!folder) {
            this.post({ type: 'fault', message: 'Open a folder to work with Kvist.' });
        }
        return folder?.uri.fsPath;
    }

    // The core refuses to start at all without a usable provider (UI_API.md §11: "a
    // headless frontend needs [credentials] pre-configured"), so a genuinely first-ever
    // run must be caught here, before spawning it, rather than shown as a startup crash.
    private async checkAndStart(): Promise<void> {
        const command = this.coreCommand();
        const workspace = this.workspacePath();
        if (!command || !workspace) {
            return;
        }
        const info = await readConfig(command, workspace);
        const current = info && findProvider(info, info.saved_provider);
        if (info && !current?.has_credentials) {
            // FIRST_RUN_PROVIDERS' own order is the display order; the source list isn't
            // sorted that way, so this is too.
            const providers = FIRST_RUN_PROVIDERS
                .map((id) => info.providers.find((item) => item.id === id))
                .filter((item): item is ProviderInfo => item !== undefined);
            this.post({ type: 'needsSetup', providers });
            return;
        }
        if (info) {
            this.post({ type: 'config', info });
        }
        return this.startCore();
    }

    private async setProvider(provider: string, apiKey: string, model: string): Promise<void> {
        const result = await this.runConfigOp<{ ok: boolean; error?: string }>('set-provider', { provider, api_key: apiKey, model });
        this.post({ type: 'setupResult', ok: result.ok, error: result.error });
        if (result.ok) {
            await this.checkAndStart();
        }
    }

    // The first-run screen's "which model?" field for a router/gateway provider (OpenRouter,
    // OmniRoute): offers the provider's live /v1/models catalog for the key the
    // person just typed, same as the terminal's own picker, before that key is ever saved.
    private async listModels(provider: string, apiKey: string): Promise<void> {
        const result = await this.runConfigOp<{ ok: boolean; error?: string; models?: string[]; model_names?: Record<string, string> }>('list-models', { provider, api_key: apiKey });
        this.post({ type: 'modelList', provider, ok: result.ok, models: result.models ?? [], modelNames: result.model_names, error: result.error });
    }

    private async runConfigOp<T extends { ok: boolean; error?: string }>(op: string, payload: unknown): Promise<T> {
        const command = this.coreCommand();
        const workspace = this.workspacePath();
        if (!command || !workspace) {
            return { ok: false, error: 'Kvist is not ready.' } as T;
        }
        const oauth = op === 'set-provider' && ['chatgpt', 'claude-agent'].includes((payload as { provider?: string })?.provider ?? '');
        return runConfig<T>(command, workspace, ['--config-op', op], JSON.stringify(payload), oauth ? 190_000 : 30_000);
    }

    private async startCore(): Promise<void> {
        if (this.core?.running) {
            return;
        }
        const command = this.coreCommand();
        const workspace = this.workspacePath();
        if (!command || !workspace) {
            return;
        }

        // A window opens its own session, so a new run is never planned against an older launch's history.
        // A core on a server is already working in its session, and a window that joins must not start another over it.
        if (!this.launched && !command.prefixArgs.includes('--remote') && !command.prefixArgs.includes('--machine')) {
            await sessionOp(command, workspace, 'launch');
            this.launched = true;
        }

        const core = new KvistCore(command);
        // stderr is shown only under /debug, so a crash would otherwise say nothing about its cause.
        let stderr = '';
        core.on('event', (event) => this.post({ type: 'event', event }));
        core.on('diagnostic', (text: string) => {
            stderr = (stderr + text).slice(-STDERR_TAIL);
            this.post({ type: 'diagnostic', text });
        });
        core.on('fault', (error: Error) => this.post({ type: 'fault', message: error.message }));
        core.on('exit', ({ code, expected }: { code: number | null; expected: boolean }) => {
            this.post({ type: 'exit', expected, code });
            if (!expected && stderr.trim()) {
                this.post({ type: 'fault', message: `The core said before stopping / Ядро перед остановкой написало:\n${stderr.trim()}` });
            }
        });
        core.start({ workspace, role: 'auto', approvalMode: 'ask', env: this.environment() });
        this.core = core;
    }

    private environment(): Record<string, string> {
        const saved = vscode.workspace.getConfiguration('kvist').get<unknown>('environment', {});
        const { valid, rejected } = splitEnvironment(saved);
        if (rejected.length > 0) {
            this.post({ type: 'fault', message: `Ignored invalid entries in "kvist.environment": ${rejected.join(', ')}` });
        }
        return valid;
    }

    // The core reads its environment once at launch, so a change means a new core. The
    // conversation stays on disk in its session; only the running process is replaced.
    private async applyEnvironment(requested: Record<string, string>): Promise<void> {
        const { valid, rejected } = splitEnvironment(requested);
        if (rejected.length > 0) {
            this.post({ type: 'fault', message: `Not saved, invalid variable names: ${rejected.join(', ')}` });
            return;
        }
        await vscode.workspace.getConfiguration('kvist').update('environment', valid, vscode.ConfigurationTarget.Global);
        this.post({ type: 'environment', env: valid });
        const previous = this.core;
        this.core = undefined;
        await previous?.stop();
        await this.startCore();
    }

    // The core's `relaunch`: this panel is its own launcher, so it saves where to work and starts its core again there.
    private async workElsewhere(machine: string | null, host: string | null, folder: string | null): Promise<void> {
        const settings = vscode.workspace.getConfiguration('kvist');
        const target = vscode.ConfigurationTarget.Global;
        await settings.update('remote.machine', machine ?? '', target);
        await settings.update('remote.host', machine ? '' : host ?? '', target);
        await settings.update('remote.workspace', machine || host ? folder ?? '' : '', target);
        const previous = this.core;
        this.core = undefined;
        await previous?.stop();
        await this.startCore();
    }

    private async sendConfig(): Promise<void> {
        const command = this.coreCommand();
        const workspace = this.workspacePath();
        if (!command || !workspace) {
            return;
        }
        const info = await readConfig(command, workspace);
        if (info) {
            this.post({ type: 'config', info });
        }
    }

    private async sendSessions(): Promise<void> {
        const command = this.coreCommand();
        const workspace = this.workspacePath();
        if (!command || !workspace) {
            return;
        }
        // "list" is "status" without the whole histories of every session.
        const list = await readJson<SessionInfo>(command.session ?? command, workspace, ['--workspace', workspace, '--session-op', 'list']);
        if (!list) {
            return;
        }
        const items = list.session_items?.map(({ name, title, updated_at }) => ({ name, title, updated_at }));
        this.post({ type: 'sessions', info: { active_session: list.active_session, session_items: items } });
    }

    // What the user saw in a session, as the events the core recorded; the panel replays them.
    private async sendHistory(name: string): Promise<void> {
        const command = this.coreCommand();
        const workspace = this.workspacePath();
        if (!command || !workspace) {
            return;
        }
        const reply = await readJson<{ ok: boolean; error?: string; has_more?: boolean; events?: { event: JournalEvent }[] }>(
            command.session ?? command,
            workspace,
            ['--workspace', workspace, '--session-op', 'history', '--session-name', name, '--history-limit', String(HISTORY_LIMIT)]
        );
        if (!reply?.ok) {
            this.post({ type: 'fault', message: `Could not load the history of "${name}"${reply?.error ? `: ${reply.error}` : ''}.` });
            return;
        }
        this.post({ type: 'history', name, events: (reply.events ?? []).map((entry) => entry.event), hasMore: reply.has_more === true });
    }

    private openScreen(url: string): void {
        let viewer: URL;
        try { viewer = new URL(url); } catch { return; }
        // Only Kvist's authenticated loopback screen viewer belongs in this tab.
        if (viewer.protocol !== 'http:' || viewer.hostname !== '127.0.0.1' || !viewer.port ||
            viewer.pathname !== '/' || !viewer.searchParams.get('t') || viewer.username || viewer.password) return;
        viewer.pathname = '/stream.mjpeg';
        const stream = viewer.href.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;');
        if (!this.screenPanel) {
            const panel = vscode.window.createWebviewPanel('kvist.browser', 'Kvist Browser', vscode.ViewColumn.Active,
                { enableScripts: false, localResourceRoots: [] });
            this.screenPanel = panel;
            panel.onDidDispose(() => { if (this.screenPanel === panel) this.screenPanel = undefined; });
        }
        this.screenPanel.webview.html = `<!DOCTYPE html><html><head><meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src ${viewer.origin}; style-src 'unsafe-inline'">
<style>html,body{margin:0;height:100%;background:#181818}body{display:flex;align-items:center;justify-content:center}img{max-width:100%;max-height:100%;object-fit:contain}</style>
<title>Kvist Browser</title></head><body><img src="${stream}" alt="Agent browser — live view only"></body></html>`;
        this.screenPanel.reveal();
    }

    private async openFile(relativePath: string, line: number | null): Promise<void> {
        const root = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
        if (!root) {
            return;
        }
        const target = path.resolve(root, relativePath);
        // The path comes from the agent's output, so it must not lead outside the workspace.
        if (path.relative(root, target).startsWith('..')) {
            return;
        }
        const position = new vscode.Position(Math.max(0, (line ?? 1) - 1), 0);
        await vscode.window.showTextDocument(vscode.Uri.file(target), { selection: new vscode.Range(position, position) });
    }

    private async signInToCloud(): Promise<void> {
        const cloud = cloudOrigin();
        if (!cloud) return;
        try {
            const url = await signInToCloud(cloud, (address) => vscode.env.openExternal(vscode.Uri.parse(address)));
            this.post({ type: 'cloudSignIn', url });
        } catch (error) {
            this.post({ type: 'cloudSignIn', url: null, error: error instanceof Error ? error.message : String(error) });
        }
    }

    private html(webview: vscode.Webview, media: vscode.Uri, resources: vscode.Uri): string {
        const script = webview.asWebviewUri(vscode.Uri.joinPath(media, 'webview.js'));
        const style = webview.asWebviewUri(vscode.Uri.joinPath(media, 'webview.css'));
        const logo = webview.asWebviewUri(vscode.Uri.joinPath(resources, 'kvist-logo.png'));
        const nonce = randomNonce();
        const cloud = cloudOrigin();
        const csp = [
            "default-src 'none'",
            `style-src ${webview.cspSource}`,
            `script-src 'nonce-${nonce}'`,
            `font-src ${webview.cspSource}`,
            // The agent's screen preview comes from Kvist's own loopback viewer.
            `img-src ${webview.cspSource} data: http://127.0.0.1:*`,
            // The panel's cloud half is the Kvist Cloud page itself.
            ...(cloud ? [`frame-src ${cloud}`] : []),
        ].join('; ');
        return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy" content="${csp}">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<link rel="stylesheet" href="${style}">
<title>Kvist</title>
</head>
<body class="${this.page ? 'workspace-page' : ''}">
<div id="root" data-logo="${logo}" data-layout="${this.page ? 'workspace' : 'panel'}" data-cloud="${escapeHtml(cloud)}" data-project="${escapeHtml(vscode.workspace.workspaceFolders?.[0]?.name ?? '')}"></div>
<script nonce="${nonce}" src="${script}"></script>
</body>
</html>`;
    }
}

function readJson<T>(command: CoreCommand, workspace: string, args: string[]): Promise<T | undefined> {
    return new Promise((resolve) => {
        execFile(command.command, [...command.prefixArgs, ...args], { cwd: workspace, timeout: 20_000, maxBuffer: 64 * 1024 * 1024, windowsHide: true }, (error, stdout) => {
            try {
                resolve(JSON.parse(stdout.trim().split('\n').at(-1) ?? '') as T);
            } catch {
                console.error('Unreadable Kvist reply', error?.message);
                resolve(undefined);
            }
        });
    });
}

async function readConfig(command: CoreCommand, workspace: string): Promise<ConfigInfo | undefined> {
    const info = await runConfig<ConfigInfo & { ok: boolean; error?: string }>(command, workspace, ['--config-info'], '', 20_000);
    if (!info.ok) {
        console.error('Kvist could not read its configuration', info.error);
        return undefined;
    }
    return info;
}

function escapeHtml(text: string): string {
    return text.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;');
}

// The Kvist Cloud the panel's cloud half shows: an origin, or "" (no cloud half) when the setting is not an http(s) address.
function cloudOrigin(): string {
    const raw = vscode.workspace.getConfiguration('kvist').get<string>('cloudUrl', '');
    try {
        const url = new URL(raw);
        return url.protocol === 'https:' || url.protocol === 'http:' ? url.origin : '';
    } catch {
        return '';
    }
}

function randomNonce(): string {
    const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789';
    return Array.from({ length: 32 }, () => alphabet[Math.floor(Math.random() * alphabet.length)]).join('');
}
