import { describe, expect, test } from "bun:test";

import type {
  PromptResponse,
  SessionConfigOption,
} from "@agentclientprotocol/sdk";

import { buildProviderAdapter } from "../../inference/adapter-factory.js";
import type { ProviderEvent } from "../../types.js";
import {
  ClaudeCodeProvider,
  parseInvokeMarkup,
  parseJsonObject,
  parseToolReply,
  renderMessages,
} from "../client.js";
import {
  type AcpProcessLike,
  ClaudeCodeAcpRuntime,
  ClaudeCodeModelUnavailableError,
  modelPin,
  sessionMeta,
  type TurnRouter,
} from "../runtime.js";

const MODEL_OPTION: SessionConfigOption = {
  id: "model",
  name: "Model",
  type: "select",
  currentValue: "sonnet",
  options: [
    { value: "sonnet", name: "Sonnet" },
    { value: "opus", name: "Opus" },
  ],
} as SessionConfigOption;

const EFFORT_OPTION: SessionConfigOption = {
  id: "effort",
  name: "Effort",
  type: "select",
  currentValue: "medium",
  options: [
    { value: "low", name: "Low" },
    { value: "medium", name: "Medium" },
    { value: "high", name: "High" },
  ],
} as SessionConfigOption;

/** Fake adapter: replies with `reply` as text chunks through the router. */
class FakeProcess implements AcpProcessLike {
  isAlive = true;
  calls: { method: string; args: unknown[] }[] = [];
  private next = 0;
  constructor(
    private readonly router: TurnRouter,
    private readonly reply: string | (() => Promise<string>),
    private readonly options: SessionConfigOption[] = [
      MODEL_OPTION,
      EFFORT_OPTION,
    ],
  ) {}

  async initialize() {
    return {};
  }
  async createSession(cwd: string, meta?: Record<string, unknown>) {
    this.calls.push({ method: "createSession", args: [cwd, meta] });
    this.next += 1;
    return { sessionId: `s${this.next}`, configOptions: this.options };
  }
  async setConfigOption(
    sessionId: string,
    configId: string,
    value: string | boolean,
  ) {
    this.calls.push({
      method: "setConfigOption",
      args: [sessionId, configId, value],
    });
    return this.options.map((o) =>
      o.id === configId
        ? ({ ...o, currentValue: value } as SessionConfigOption)
        : o,
    );
  }
  async prompt(sessionId: string, text: string): Promise<PromptResponse> {
    this.calls.push({ method: "prompt", args: [sessionId, text] });
    const reply =
      typeof this.reply === "string" ? this.reply : await this.reply();
    for (const piece of [reply.slice(0, 3), reply.slice(3)]) {
      if (!piece) {
        continue;
      }
      await this.router.sessionUpdate({
        sessionId,
        update: {
          sessionUpdate: "agent_message_chunk",
          content: { type: "text", text: piece },
        },
      } as never);
    }
    return {
      stopReason: "end_turn",
      usage: {
        inputTokens: 12,
        outputTokens: 5,
        totalTokens: 17,
        cachedReadTokens: 3,
      },
    } as PromptResponse;
  }
  async cancel(sessionId: string) {
    this.calls.push({ method: "cancel", args: [sessionId] });
  }
  async closeSession(sessionId: string) {
    this.calls.push({ method: "closeSession", args: [sessionId] });
  }
  kill() {
    this.isAlive = false;
  }
  methods() {
    return this.calls.map((c) => c.method);
  }
}

function setup(reply: string | (() => Promise<string>), maxConcurrent = 2) {
  let fake: FakeProcess | null = null;
  let starts = 0;
  const runtime = new ClaudeCodeAcpRuntime(
    async (router) => {
      starts += 1;
      fake = new FakeProcess(router, reply);
      return fake;
    },
    maxConcurrent,
    () => "/tmp/cc-test",
  );
  const provider = new ClaudeCodeProvider("opus", { runtime: () => runtime });
  return { provider, runtime, fake: () => fake!, starts: () => starts };
}

const user = (text: string) => ({
  role: "user" as const,
  content: [{ type: "text" as const, text }],
});

describe("ClaudeCodeProvider", () => {
  test("plain completion: system prompt in session meta, streamed text, usage, session closed", async () => {
    const { provider, fake } = setup("Hello there");
    const events: ProviderEvent[] = [];
    const res = await provider.sendMessage([user("hi")], {
      systemPrompt: "You are Vellum.",
      config: { effort: "high" } as never,
      onEvent: (e) => events.push(e),
    });

    expect(res.content).toEqual([{ type: "text", text: "Hello there" }]);
    expect(res.stopReason).toBe("end_turn");
    expect(res.actualProvider).toBe("claude-code");
    expect(res.usage).toEqual({
      inputTokens: 12,
      outputTokens: 5,
      cacheReadInputTokens: 3,
    });
    expect(events).toEqual([
      { type: "text_delta", text: "Hel" },
      { type: "text_delta", text: "lo there" },
    ]);

    const [cwd, meta] = fake().calls[0].args;
    expect(cwd).toBe("/tmp/cc-test");
    expect(meta).toEqual(sessionMeta("You are Vellum.", "opus"));
    expect(meta).toMatchObject({
      disableBuiltInTools: true,
      claudeCode: { options: { settingSources: [] } },
    });
    await Bun.sleep(0);
    expect(fake().methods()).toEqual([
      "createSession",
      "setConfigOption", // model sonnet → opus
      "setConfigOption", // effort medium → high
      "prompt",
      "closeSession",
    ]);
    expect(fake().calls[1].args).toEqual(["s1", "model", "opus"]);
    expect(fake().calls[2].args).toEqual(["s1", "effort", "high"]);
  });

  test("forced single-tool call returns a tool_use block parsed from JSON", async () => {
    const { provider, fake } = setup('```json\n{"selected": ["a", "b"]}\n```');
    const events: ProviderEvent[] = [];
    const res = await provider.sendMessage([user("pick pages")], {
      tools: [
        {
          name: "select_pages",
          description: "pick",
          input_schema: { type: "object" },
        },
      ],
      config: { tool_choice: { type: "tool", name: "select_pages" } } as never,
      onEvent: (e) => events.push(e),
    });
    expect(res.stopReason).toBe("tool_use");
    expect(res.content).toHaveLength(1);
    const block = res.content[0] as {
      type: string;
      name: string;
      input: unknown;
    };
    expect(block.type).toBe("tool_use");
    expect(block.name).toBe("select_pages");
    expect(block.input).toEqual({ selected: ["a", "b"] });
    expect(events).toEqual([]); // tool JSON is not streamed as user-facing text
    const promptText = String(
      fake().calls.find((c) => c.method === "prompt")!.args[1],
    );
    expect(promptText).toContain("pick pages");
    expect(promptText).toContain('"select_pages"');
  });

  test("forced tool with unparseable reply comes back as text for the caller's retry", async () => {
    const { provider } = setup("sorry, no JSON here");
    const res = await provider.sendMessage([user("x")], {
      tools: [{ name: "t", description: "d", input_schema: {} }],
      config: { tool_choice: { type: "tool", name: "t" } } as never,
    });
    expect(res.content).toEqual([
      { type: "text", text: "sorry, no JSON here" },
    ]);
    expect(res.stopReason).toBe("end_turn");
  });

  const REMEMBER = {
    name: "remember",
    description: "save a fact",
    input_schema: { type: "object" },
  };

  test("open tool use: a tool-call reply returns a tool_use block", async () => {
    const { provider, fake } = setup(
      '{"text": "", "tool_calls": [{"name": "remember", "input": {"fact": "likes tea"}}]}',
    );
    const events: ProviderEvent[] = [];
    const res = await provider.sendMessage([user("I like tea")], {
      tools: [REMEMBER],
      onEvent: (e) => events.push(e),
    });
    expect(res.stopReason).toBe("tool_use");
    expect(res.content).toHaveLength(1);
    const block = res.content[0] as {
      type: string;
      id: string;
      name: string;
      input: unknown;
    };
    expect(block.type).toBe("tool_use");
    expect(block.name).toBe("remember");
    expect(block.id).toStartWith("toolu_cc_");
    expect(block.input).toEqual({ fact: "likes tea" });
    expect(events).toEqual([]);
    const promptText = String(
      fake().calls.find((c) => c.method === "prompt")!.args[1],
    );
    expect(promptText).toContain('"tool_calls"');
    expect(promptText).toContain('"remember"');
  });

  test("open tool use: mixed text and tool calls return both blocks", async () => {
    const { provider } = setup(
      '{"text": "Noted.", "tool_calls": [{"name": "remember", "input": {"fact": "x"}}]}',
    );
    const events: ProviderEvent[] = [];
    const res = await provider.sendMessage([user("x")], {
      tools: [REMEMBER],
      onEvent: (e) => events.push(e),
    });
    expect(res.content.map((b) => b.type)).toEqual(["text", "tool_use"]);
    expect(res.stopReason).toBe("tool_use");
    expect(events).toEqual([{ type: "text_delta", text: "Noted." }]);
  });

  test("open tool use: a plain or empty-calls reply returns text", async () => {
    for (const reply of [
      "Just text.",
      '{"text": "Just text.", "tool_calls": []}',
    ]) {
      const { provider } = setup(reply);
      const res = await provider.sendMessage([user("x")], {
        tools: [REMEMBER],
      });
      expect(res.content).toEqual([{ type: "text", text: "Just text." }]);
      expect(res.stopReason).toBe("end_turn");
    }
  });

  test("open tool use: a call to a tool that wasn't offered is dropped", async () => {
    const { provider } = setup(
      '{"text": "ok", "tool_calls": [{"name": "bash", "input": {"cmd": "ls"}}]}',
    );
    const res = await provider.sendMessage([user("x")], { tools: [REMEMBER] });
    expect(res.content).toEqual([{ type: "text", text: "ok" }]);
    expect(res.stopReason).toBe("end_turn");
    expect(
      parseToolReply(
        '{"tool_calls": [{"name": "remember", "input": [1]}]}',
        new Set(["remember"]),
      ),
    ).toEqual([]);
  });

  const SHELL = {
    name: "bash",
    description: "run a command",
    input_schema: {
      type: "object",
      properties: {
        command: { type: "string" },
        timeout: { type: "number" },
      },
    },
  };
  const WRITE = {
    name: "file_write",
    description: "write a file",
    input_schema: {
      type: "object",
      properties: { path: { type: "string" }, content: { type: "string" } },
    },
  };

  test("open tool use: a reply in invoke markup returns its first call as tool_use", async () => {
    const reply = [
      "Let me look first.",
      '<invoke name="bash">',
      '<parameter name="command">',
      "ls pages",
      "</parameter>",
      '<parameter name="timeout">',
      "30",
      "</parameter>",
      "</invoke>",
      '<invoke name="file_write">',
      '<parameter name="path">pages/a.md</parameter>',
      '<parameter name="content">guessed</parameter>',
      "</invoke>",
      "Done.",
    ].join("\n");
    const { provider } = setup(reply);
    const res = await provider.sendMessage([user("x")], {
      tools: [SHELL, WRITE],
    });
    expect(res.stopReason).toBe("tool_use");
    expect(res.content).toHaveLength(2);
    expect(res.content[0]).toEqual({
      type: "text",
      text: "Let me look first.",
    });
    const call = res.content[1] as {
      type: string;
      id: string;
      name: string;
      input: unknown;
    };
    expect(call.type).toBe("tool_use");
    expect(call.id).toStartWith("toolu_cc_");
    expect(call.name).toBe("bash");
    expect(call.input).toEqual({ command: "ls pages", timeout: 30 });
  });

  test("parseInvokeMarkup keeps string values raw and reads other values as JSON", () => {
    const blocks = parseInvokeMarkup(
      '<function_calls>\n<invoke name="file_write">\n<parameter name="path">\n[1]\n</parameter>\n<parameter name="content">\nline 1\n\nline 2\n</parameter>\n<parameter name="extra">{"a": 1}</parameter>\n</invoke>\n</function_calls>',
      [WRITE],
    );
    expect(blocks).toHaveLength(1);
    expect((blocks![0] as { input: unknown }).input).toEqual({
      path: "[1]",
      content: "line 1\n\nline 2",
      extra: { a: 1 },
    });
  });

  test("parseInvokeMarkup returns null with no complete call or an unoffered first call", () => {
    expect(parseInvokeMarkup("just text", [SHELL])).toBeNull();
    expect(
      parseInvokeMarkup(
        '<invoke name="bash">\n<parameter name="command">\nls',
        [SHELL],
      ),
    ).toBeNull();
    expect(
      parseInvokeMarkup(
        '<invoke name="recall"><parameter name="query">q</parameter></invoke>' +
          '<invoke name="bash"><parameter name="command">ls</parameter></invoke>',
        [SHELL],
      ),
    ).toBeNull();
  });

  test("parseInvokeMarkup ignores a truncated trailing call", () => {
    const blocks = parseInvokeMarkup(
      '<invoke name="bash"><parameter name="command">ls</parameter></invoke>\n<invoke name="bash">\n<parameter name="command">\npw',
      [SHELL],
    );
    expect(blocks).toHaveLength(1);
    expect((blocks![0] as { input: unknown }).input).toEqual({
      command: "ls",
    });
  });

  test("open tool use: a follow-up renders the tool result against its call id", async () => {
    const { provider, fake } = setup('{"text": "Saved.", "tool_calls": []}');
    await provider.sendMessage(
      [
        user("I like tea"),
        {
          role: "assistant",
          content: [
            {
              type: "tool_use",
              id: "toolu_1",
              name: "remember",
              input: { fact: "tea" },
            },
          ],
        },
        {
          role: "user",
          content: [
            { type: "tool_result", tool_use_id: "toolu_1", content: "stored" },
          ],
        },
      ],
      { tools: [REMEMBER] },
    );
    const promptText = String(
      fake().calls.find((c) => c.method === "prompt")!.args[1],
    );
    expect(promptText).toContain(
      '[tool call toolu_1 remember: {"fact":"tea"}]',
    );
    expect(promptText).toContain("[tool result for toolu_1: stored]");
  });

  test("a full model ID is pinned by meta when the adapter serves its family", async () => {
    const { provider, fake } = setup("ok");
    const res = await provider.sendMessage([user("x")], {
      config: { model: "claude-sonnet-5-5" } as never,
    });
    expect(res.model).toBe("claude-sonnet-5-5");
    expect((res.rawResponse as { servedModel: string }).servedModel).toBe(
      "claude-sonnet-5-5",
    );
    const meta = fake().calls[0].args[1] as {
      claudeCode: { options: { model: string } };
    };
    expect(meta.claudeCode.options.model).toBe("claude-sonnet-5-5");
    expect(fake().methods()).not.toContain("setConfigOption");
  });

  test("a model the adapter doesn't serve fails and still closes the session", async () => {
    const { provider, fake } = setup("ok");
    await expect(
      provider.sendMessage([user("x")], {
        config: { model: "claude-haiku-5-5" } as never,
      }),
    ).rejects.toBeInstanceOf(ClaudeCodeModelUnavailableError);
    await Bun.sleep(0);
    expect(fake().methods()).toContain("closeSession");
    expect(fake().methods()).not.toContain("prompt");
  });

  test("one adapter process is reused across calls", async () => {
    const { provider, starts, fake } = setup("ok");
    await provider.sendMessage([user("1")]);
    await provider.sendMessage([user("2")]);
    expect(starts()).toBe(1);
    expect(
      fake()
        .methods()
        .filter((m) => m === "createSession"),
    ).toHaveLength(2);
  });

  test("concurrency is bounded", async () => {
    let inFlight = 0;
    let peak = 0;
    const { provider } = setup(async () => {
      inFlight += 1;
      peak = Math.max(peak, inFlight);
      await Bun.sleep(5);
      inFlight -= 1;
      return "ok";
    }, 2);
    await Promise.all(
      [1, 2, 3, 4, 5].map((n) => provider.sendMessage([user(String(n))])),
    );
    expect(peak).toBe(2);
  });

  test("abort cancels the in-flight prompt and still closes the session", async () => {
    const controller = new AbortController();
    const { provider, fake } = setup(async () => {
      controller.abort();
      await Bun.sleep(1);
      return "late";
    });
    await provider.sendMessage([user("x")], { signal: controller.signal });
    await Bun.sleep(0);
    expect(fake().methods()).toContain("cancel");
    expect(fake().methods()).toContain("closeSession");
  });

  test("the adapter factory builds this provider for the claude-code catalog id", () => {
    const adapter = buildProviderAdapter("claude-code", {
      apiKey: "",
      model: "opus",
      streamTimeoutMs: 1000,
      useNativeWebSearch: false,
    });
    expect(adapter).toBeInstanceOf(ClaudeCodeProvider);
    expect(adapter?.defaultModel).toBe("opus");
  });
});

describe("helpers", () => {
  test("renderMessages passes a single user message through and lays out history", () => {
    expect(renderMessages([user("just this")])).toBe("just this");
    const text = renderMessages([
      user("q1"),
      { role: "assistant", content: [{ type: "text", text: "a1" }] },
      user("q2"),
    ]);
    expect(text).toContain("User: q1\n\nAssistant: a1\n\nUser: q2");
  });

  test("modelPin sets listed aliases and accepts unlisted IDs without a model option", () => {
    const info = {
      model: "sonnet",
      modelConfigId: "model",
      availableModels: [
        { value: "sonnet", label: "Sonnet" },
        { value: "opus", label: "Opus" },
      ],
    };
    expect(modelPin(undefined, info)).toEqual({});
    expect(modelPin("opus", info)).toEqual({
      setOption: "opus",
      served: "opus",
    });
    // The session is on the requested family, or on an alias that can't be checked.
    expect(modelPin("claude-sonnet-5-5", info)).toEqual({
      served: "claude-sonnet-5-5",
    });
    expect(modelPin("claude-opus-5-5", { ...info, model: "default" })).toEqual({
      served: "claude-opus-5-5",
    });
    // The adapter moved the session to another family (ANTHROPIC_MODEL or user settings).
    expect(() => modelPin("claude-opus-5-5", info)).toThrow(
      /switched the session to "sonnet"/,
    );
    expect(() => modelPin("gpt-5", info)).toThrow(
      ClaudeCodeModelUnavailableError,
    );
    expect(modelPin("anything", { availableModels: [] })).toEqual({
      served: "anything",
    });
  });

  test("parseJsonObject tolerates fences and prose", () => {
    expect(parseJsonObject('{"a":1}')).toEqual({ a: 1 });
    expect(parseJsonObject('Here you go:\n```json\n{"a": [1]}\n```')).toEqual({
      a: [1],
    });
    expect(parseJsonObject("[1,2]")).toBeNull();
    expect(parseJsonObject("nope")).toBeNull();
  });
});
