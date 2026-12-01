/**
 * `claude-code` LLM provider: Claude Code (over ACP) as a Vellum `Provider`.
 *
 * Claude Code's own tools stay off (see `runtime.ts`); Vellum owns the agent
 * loop. What it serves:
 *
 * - **Plain completions:** Vellum's system prompt and messages go to Claude
 *   Code as one prompt.
 * - **Forced single-tool calls** (`config.tool_choice = {type: "tool", name}`
 *   with that tool in `tools`): the structured-output pattern several call
 *   sites use (e.g. the memory v3 selector). The model is asked for JSON
 *   matching the tool's input schema, and the reply is returned as a
 *   `tool_use` block, so callers need no changes.
 * - **Open tool use** (tools offered, none forced): the tool list goes into the
 *   prompt and the model replies with one JSON object `{"text", "tool_calls"}`.
 *   Calls to offered tools come back as `tool_use` blocks with fresh ids and
 *   stop reason `tool_use`; Vellum's agent loop runs them (with its own
 *   permissions) and sends the results back on the next request, where the
 *   transcript shows each result against its call id. A reply in the model's
 *   native `<invoke>` tool-call markup is read the same way; any other reply
 *   comes back as plain text.
 */

import { randomUUID } from "node:crypto";

import { getLogger } from "../../util/logger.js";
import type {
  ContentBlock,
  Message,
  Provider,
  ProviderResponse,
  SendMessageOptions,
} from "../types.js";
import { type ClaudeCodeAcpRuntime, getClaudeCodeRuntime } from "./runtime.js";

const log = getLogger("claude-code-provider");

export const CLAUDE_CODE_PROVIDER_ID = "claude-code";

export interface ClaudeCodeProviderOptions {
  /** Effort used when the call's config doesn't set one. */
  defaultEffort?: string;
  runtime?: () => ClaudeCodeAcpRuntime;
}

type ForcedTool = { name: string; description: string; input_schema: object };

function blockToText(block: ContentBlock): string {
  switch (block.type) {
    case "text":
      return block.text;
    case "tool_use":
      return `[tool call ${block.id} ${block.name}: ${JSON.stringify(block.input)}]`;
    case "tool_result": {
      const content = (block as { content?: unknown }).content;
      const text =
        typeof content === "string"
          ? content
          : Array.isArray(content)
            ? content
                .map((c) =>
                  c && typeof c === "object" && "text" in c
                    ? String(c.text)
                    : "",
                )
                .join("")
            : "";
      const id = (block as { tool_use_id?: string }).tool_use_id ?? "";
      const failed = (block as { is_error?: boolean }).is_error
        ? " (error)"
        : "";
      return `[tool result for ${id}${failed}: ${text}]`;
    }
    case "image":
      return "[image omitted]";
    case "file":
      return "[file omitted]";
    default:
      return "";
  }
}

function messageText(message: Message): string {
  return message.content.map(blockToText).filter(Boolean).join("\n");
}

/**
 * One prompt from Vellum's message list. A single user message passes through
 * as is; a longer history is laid out as a transcript ending on the latest
 * message, since each call is a fresh, stateless session.
 */
export function renderMessages(messages: Message[]): string {
  if (messages.length === 1 && messages[0].role === "user") {
    return messageText(messages[0]);
  }
  const lines = messages.map(
    (m) => `${m.role === "user" ? "User" : "Assistant"}: ${messageText(m)}`,
  );
  return (
    "The conversation so far is below. Write the Assistant's next reply.\n\n" +
    lines.join("\n\n")
  );
}

export function forcedToolInstruction(tool: ForcedTool): string {
  return (
    `\n\nRespond with ONLY a JSON object, with no prose and no code fences. The ` +
    `object is the input to the tool "${tool.name}" (${tool.description}) and ` +
    `must match this JSON Schema:\n${JSON.stringify(tool.input_schema)}`
  );
}

/** The first JSON object in a reply, tolerating code fences and stray prose. */
export function parseJsonObject(text: string): Record<string, unknown> | null {
  const unfenced = text.replace(/```(?:json)?/gi, "").trim();
  for (const candidate of [
    unfenced,
    unfenced.slice(unfenced.indexOf("{"), unfenced.lastIndexOf("}") + 1),
  ]) {
    if (!candidate) {
      continue;
    }
    try {
      const parsed: unknown = JSON.parse(candidate);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        return parsed as Record<string, unknown>;
      }
    } catch {
      // try the next candidate
    }
  }
  return null;
}

type ToolMode =
  | { kind: "forced"; tool: ForcedTool }
  | { kind: "open"; tools: ForcedTool[]; mustCall: boolean }
  | null;

function toolMode(options?: SendMessageOptions): ToolMode {
  const tools = options?.tools ?? [];
  if (tools.length === 0) {
    return null;
  }
  const choice = (options?.config as { tool_choice?: unknown } | undefined)
    ?.tool_choice as { type?: string; name?: string } | undefined;
  const named =
    choice?.type === "tool"
      ? tools.find((t) => t.name === choice.name)
      : undefined;
  if (named) {
    return { kind: "forced", tool: named };
  }
  return { kind: "open", tools, mustCall: choice?.type === "any" };
}

export function openToolInstruction(
  tools: ForcedTool[],
  mustCall = false,
): string {
  const list = tools.map((t) => ({
    name: t.name,
    description: t.description,
    input_schema: t.input_schema,
  }));
  return (
    `\n\nYou can call the tools listed below. Respond with ONLY a JSON object, ` +
    `with no prose and no code fences, of the form ` +
    `{"text": "<your reply to the user, or empty>", "tool_calls": ` +
    `[{"name": "<tool name>", "input": {<arguments matching its input_schema>}}]}. ` +
    (mustCall
      ? `You must call at least one tool. `
      : `Use an empty "tool_calls" list when you call no tool. `) +
    `Tool results come ` +
    `back in the next message as [tool result for <call id>: ...].\n` +
    `Tools:\n${JSON.stringify(list)}`
  );
}

/**
 * Content blocks from an open-tool-use reply: the text, then a `tool_use`
 * block per call to an offered tool. Null when the reply isn't the JSON shape.
 */
export function parseToolReply(
  text: string,
  offered: Set<string>,
): ContentBlock[] | null {
  const obj = parseJsonObject(text);
  if (
    !obj ||
    (typeof obj.text !== "string" && !Array.isArray(obj.tool_calls))
  ) {
    return null;
  }
  const blocks: ContentBlock[] = [];
  if (typeof obj.text === "string" && obj.text) {
    blocks.push({ type: "text", text: obj.text });
  }
  const calls = Array.isArray(obj.tool_calls) ? obj.tool_calls : [];
  for (const call of calls) {
    const c = call as { name?: unknown; input?: unknown } | null;
    const input = c?.input ?? {};
    if (
      !c ||
      typeof c.name !== "string" ||
      !offered.has(c.name) ||
      typeof input !== "object" ||
      Array.isArray(input) ||
      input === null
    ) {
      log.warn(
        { tool: typeof c?.name === "string" ? c.name : null },
        "Dropping a tool call to a tool that wasn't offered or has no object input",
      );
      continue;
    }
    blocks.push({
      type: "tool_use",
      id: `toolu_cc_${randomUUID()}`,
      name: c.name,
      input: input as Record<string, unknown>,
    });
  }
  return blocks;
}

const INVOKE_RE =
  /<(?:[\w-]+:)?invoke\s+name="([^"]+)"\s*>([\s\S]*?)<\/(?:[\w-]+:)?invoke>/g;
const PARAMETER_RE =
  /<(?:[\w-]+:)?parameter\s+name="([^"]+)"\s*>([\s\S]*?)<\/(?:[\w-]+:)?parameter>/g;
const CALLS_WRAPPER_RE = /<\/?(?:[\w-]+:)?function_calls\s*>/g;

function schemaType(tool: ForcedTool, param: string): unknown {
  const props = (tool.input_schema as { properties?: unknown }).properties;
  if (!props || typeof props !== "object") {
    return undefined;
  }
  const prop = (props as Record<string, unknown>)[param];
  return prop && typeof prop === "object"
    ? (prop as { type?: unknown }).type
    : undefined;
}

function parameterValue(raw: string, type: unknown): unknown {
  const value = raw.replace(/^\r?\n/, "").replace(/\r?\n$/, "");
  if (type === "string") {
    return value;
  }
  try {
    return JSON.parse(value.trim());
  } catch {
    return value;
  }
}

/**
 * Content blocks from a reply written in the model's native tool-call markup
 * (`<invoke name="..."><parameter name="...">...</parameter></invoke>`, with
 * or without a `<function_calls>` wrapper), which Claude models fall back to
 * on long agentic prompts instead of the requested JSON. Such a reply often
 * chains many calls as if each result were already known, so only the first
 * call is taken: the agent loop runs it and the model continues from its real
 * result. Text before that call becomes a text block; everything after it is
 * dropped. One newline on each side of a parameter value is trimmed; a value
 * whose schema type is `string` keeps the rest as is, any other value is read
 * as JSON when it parses. Null when the reply holds no complete call or its
 * first complete call names a tool that wasn't offered.
 */
export function parseInvokeMarkup(
  text: string,
  tools: ForcedTool[],
): ContentBlock[] | null {
  const match = INVOKE_RE.exec(text);
  INVOKE_RE.lastIndex = 0;
  if (!match) {
    return null;
  }
  const tool = tools.find((t) => t.name === match[1]);
  if (!tool) {
    log.warn(
      { tool: match[1] },
      "Markup tool call names a tool that wasn't offered; returning the reply as text",
    );
    return null;
  }
  const input: Record<string, unknown> = {};
  for (const param of match[2].matchAll(PARAMETER_RE)) {
    input[param[1]] = parameterValue(param[2], schemaType(tool, param[1]));
  }
  const dropped = [...text.slice(match.index).matchAll(INVOKE_RE)].length - 1;
  if (dropped > 0) {
    log.info(
      { tool: tool.name, dropped },
      "Took the first markup tool call; later chained calls dropped",
    );
  }
  const call: ContentBlock = {
    type: "tool_use",
    id: `toolu_cc_${randomUUID()}`,
    name: tool.name,
    input,
  };
  const before = text
    .slice(0, match.index)
    .replace(CALLS_WRAPPER_RE, "")
    .trim();
  return before ? [{ type: "text", text: before }, call] : [call];
}

const STOP_REASONS: Record<string, string> = {
  end_turn: "end_turn",
  max_tokens: "max_tokens",
  max_turn_requests: "max_tokens",
  refusal: "refusal",
  cancelled: "cancelled",
};

export class ClaudeCodeProvider implements Provider {
  readonly name = CLAUDE_CODE_PROVIDER_ID;
  // Claude models: let the local estimator use Anthropic's rules.
  readonly tokenEstimationProvider = "anthropic";
  private readonly runtime: () => ClaudeCodeAcpRuntime;

  constructor(
    readonly defaultModel: string,
    private readonly options: ClaudeCodeProviderOptions = {},
  ) {
    this.runtime = options.runtime ?? getClaudeCodeRuntime;
  }

  async sendMessage(
    messages: Message[],
    options?: SendMessageOptions,
  ): Promise<ProviderResponse> {
    const mode = toolMode(options);
    const config = (options?.config ?? {}) as {
      model?: string;
      effort?: string;
    };
    const model = config.model || this.defaultModel;
    const effort =
      config.effort && config.effort !== "none"
        ? config.effort
        : this.options.defaultEffort;
    const prompt =
      renderMessages(messages) +
      (mode?.kind === "forced"
        ? forcedToolInstruction(mode.tool)
        : mode?.kind === "open"
          ? openToolInstruction(mode.tools, mode.mustCall)
          : "");

    const result = await this.runtime().runTurn({
      systemPrompt: options?.systemPrompt,
      prompt,
      model,
      effort,
      signal: options?.signal,
      // Tool JSON is not user-facing text, so it isn't streamed as it arrives.
      onText: mode
        ? undefined
        : (text) => options?.onEvent?.({ type: "text_delta", text }),
      onThinking: (thinking) =>
        options?.onEvent?.({ type: "thinking_delta", thinking }),
    });

    let content: ContentBlock[] = [{ type: "text", text: result.text }];
    let stopReason = STOP_REASONS[result.stopReason] ?? result.stopReason;
    if (mode?.kind === "forced") {
      const input = parseJsonObject(result.text);
      // Unparseable JSON returns as text, so the caller's own "no tool_use"
      // handling (retry, fallback) applies.
      if (input) {
        content = [
          {
            type: "tool_use",
            id: `toolu_cc_${randomUUID()}`,
            name: mode.tool.name,
            input,
          },
        ];
        stopReason = "tool_use";
      }
    } else if (mode?.kind === "open") {
      const blocks =
        parseToolReply(result.text, new Set(mode.tools.map((t) => t.name))) ??
        parseInvokeMarkup(result.text, mode.tools);
      if (blocks) {
        content = blocks;
        if (blocks.some((b) => b.type === "tool_use")) {
          stopReason = "tool_use";
        }
      }
      for (const b of content) {
        if (b.type === "text" && b.text) {
          options?.onEvent?.({ type: "text_delta", text: b.text });
        }
      }
    }

    return {
      content,
      model: result.model ?? model,
      actualProvider: CLAUDE_CODE_PROVIDER_ID,
      usage: result.usage,
      stopReason,
      rawRequest: {
        transport: "acp",
        model,
        effort: effort ?? null,
        forcedTool: mode?.kind === "forced" ? mode.tool.name : null,
        offeredTools:
          mode?.kind === "open" ? mode.tools.map((t) => t.name) : [],
        systemPromptChars: options?.systemPrompt?.length ?? 0,
        promptChars: prompt.length,
      },
      rawResponse: {
        servedModel: result.model ?? null,
        adapterModel: result.adapterModel ?? null,
        stopReason: result.stopReason,
        timings: result.timings,
        usage: result.usage,
      },
    };
  }
}
