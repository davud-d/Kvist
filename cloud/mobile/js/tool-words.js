// Kvist names every tool call for the person (docs/TOOL_VIEW.md): an event carries `tool` = {kind, name: {en, ru}, target, input}.
// These pages were drawn for the core's own action names, and the history still holds events of that time. So an event is put into
// the one form the reducers know, here, before they read it. An older event passes
// unchanged. The same file is cloud/mobile/js/tool-words.js and cloud/workspace/js/tool-words.js (a test keeps them equal).

/** The action whose card draws a call of this kind; the file calls among them decide what counts as a made file. */
const ACTIONS = {
  terminal: "run_shell", read: "read_file", write: "write_file", delete: "delete_file", list: "list_dir", search: "search_code",
  git: "git_diff", skill: "skill_call", plan: "propose_plan", question: "ask_user", wait: "wait", helper: "helper", memory: "memory",
  conversations: "sessions", schedule: "schedule", image: "generate_image", variants: "executor", handoff: "delegate_task",
  feedback: "feedback", tasks: "tasks", answer: "final_answer",
};

function actionOf({ kind, input }) {
  // Text that replaces nothing is added at the end. A call still being written has not said yet: it is taken as a change.
  if (kind === "edit") return input && !("old_text" in input) ? "append_file" : "replace_in_file";
  if (kind === "web") return input?.url ? "fetch_url" : "web_search";
  return ACTIONS[kind] ?? "other";
}

/** An address as people say it: without the letters every one of them begins with. */
const plainTarget = (target) => (/^https?:\/\/\S+$/.test(target) ? target.replace(/^https?:\/\/(www\.)?/, "").replace(/\/$/, "") : target);

const nameOf = (tool, language) => tool.name?.[language] || tool.name?.en || "";

/** "Поиск еды: лагман"; a command is named by what it is for, a question by its own words. */
export function callLabel(tool, language) {
  const name = nameOf(tool, language), target = plainTarget(String(tool.target ?? "").trim());
  if (tool.kind === "terminal") return tool.purpose || target || name;
  if (tool.kind === "question") return target || name;
  return name && target ? `${name}: ${target}` : name || target;
}

function argumentsOf(tool) {
  const input = tool.input ?? {};
  return {
    ...input,
    // Adding to a file is drawn as the text that is added.
    ...(actionOf(tool) === "append_file" ? { content: input.new_text } : {}),
    ...(tool.kind === "question" ? { question: tool.target } : {}),
    // Whose call it is, in both languages: a screen tells its skill by name (panels/screen.js).
    ...(tool.skill ? { skill_names: Object.values(tool.skill) } : {}),
  };
}

const WITH_CALLS = new Set(["step", "action_result", "call_begin", "call_stream", "helper_activity", "executor_activity"]);

export function inToolWords(ev, language) {
  if (!WITH_CALLS.has(ev.type)) return ev;
  const { tool } = ev;
  // A step without a tool is only what Kvist says before she goes on: words, and no card.
  if (ev.type === "step" && !tool && !ev.action_type) return { ...ev, action_type: "final_answer" };
  if (!tool || typeof tool !== "object") return ev;
  const action = actionOf(tool);
  if (ev.type === "action_result") {
    // What a skill's call "says" is its own id and the seconds; the check mark says the rest, a failure has its reason.
    return tool.kind === "skill" && ev.ok ? { ...ev, action_type: action, summary: "", output: "" } : { ...ev, action_type: action };
  }
  const label = callLabel(tool, language);
  if (ev.type === "call_begin" || ev.type === "call_stream") return { ...ev, tool: action, path: ev.path ?? tool.input?.path, description: label };
  return { ...ev, action_type: action, action_description: label, action_args: argumentsOf(tool), label };
}
