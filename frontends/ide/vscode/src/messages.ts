import type { CoreEvent, JournalEvent } from '../../../tui/ink/protocol';

export interface ProviderInfo {
    id: string;
    label: string;
    custom: boolean;
    has_credentials: boolean;
    auth_type?: "oauth" | "api_key";
    requires_manual_models: boolean;
}

export interface ConfigInfo {
    saved_provider: string;
    saved_role: string;
    providers: ProviderInfo[];
    // Providers the person defined themselves (id `custom:<name>`) are listed apart from the built-in ones.
    custom_providers?: ProviderInfo[];
}

/** A provider by id, among the built-in ones and the person's own. */
export function findProvider(info: ConfigInfo, id: string): ProviderInfo | undefined {
    return [...info.providers, ...(info.custom_providers ?? [])].find((item) => item.id === id);
}

export interface SessionItem {
    name: string;
    title: string;
    updated_at: number;
}

export interface SessionInfo {
    active_session?: string;
    session_items?: SessionItem[];
}

export type ToWebview =
    | { type: 'event'; event: CoreEvent }
    | { type: 'exit'; expected: boolean; code: number | null }
    | { type: 'diagnostic'; text: string }
    | { type: 'fault'; message: string }
    | { type: 'config'; info: ConfigInfo }
    | { type: 'sessions'; info: SessionInfo }
    | { type: 'invoke'; name: string; args: string[] }
    | { type: 'attached'; paths: string[] }
    | { type: 'environment'; env: Record<string, string> }
    | { type: 'history'; name: string; events: JournalEvent[]; hasMore: boolean }
    | { type: 'needsSetup'; providers: ProviderInfo[] }
    | { type: 'setupResult'; ok: boolean; error?: string }
    | { type: 'modelList'; provider: string; ok: boolean; models: string[]; modelNames?: Record<string, string>; error?: string }
    | { type: 'showSettings' }
    // The end of a Kvist Cloud sign-in in the system browser: the address that gives the framed cloud page its
    // session, or null with what went wrong.
    | { type: 'cloudSignIn'; url: string | null; error?: string };

export type ToHost =
    | { type: 'ready' }
    | { type: 'submit'; text: string }
    | { type: 'command'; name: string; args: string[] }
    | { type: 'respond'; requestId: string; answer: boolean | string | null; remember: boolean }
    | { type: 'cancel' }
    | { type: 'pause' }
    // A `/btw` answer nobody will read: its card was closed before it was done.
    | { type: 'stopBtw'; btwId: string }
    // A core on a server lets one frontend write; this asks to be that one.
    | { type: 'takeover' }
    // The core asked the panel to work on another machine (a saved one, an address, or null for this computer).
    | { type: 'relaunch'; machine: string | null; host: string | null; folder: string | null; session: string | null }
    | { type: 'stopHelper'; agentId: string }
    // The person pressed "undo" beside a line Kvist had just remembered.
    | { type: 'undoRemembered'; lineId: string }
    | { type: 'pickFiles' }
    | { type: 'getConfig' }
    | { type: 'getEnvironment' }
    | { type: 'setEnvironment'; env: Record<string, string> }
    | { type: 'getSessions' }
    | { type: 'getHistory'; name: string }
    | { type: 'setProvider'; provider: string; apiKey: string; model: string }
    | { type: 'listModels'; provider: string; apiKey: string }
    | { type: 'openFile'; path: string; line: number | null }
    | { type: 'openLink'; url: string }
    | { type: 'openScreen'; url: string }
    // The session on screen, "" while it has no name yet: a host may show it next to its own title.
    | { type: 'sessionTitle'; title: string }
    // The framed Kvist Cloud page asked to sign in: the host does it in the system browser.
    | { type: 'cloudSignIn' };
