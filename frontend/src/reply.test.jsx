import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import PromptManager from "./components/PromptManager.jsx";
import ReplyEditor from "./components/ReplyEditor.jsx";
import WritingStyle from "./components/WritingStyle.jsx";
import { ApiError } from "./api/client.js";

const email = { message_id: "m1", sender: "Boss <boss@corp.com>" };
const draft = (o = {}) => ({
  id: 5, message_id: "m1", thread_id: "t1", to_addr: "Boss <boss@corp.com>", subject: "Re: Budget", body: "Hi, will do.",
  guidance_source: "default", prompt_id: null, prompt_name: null, tone: null, generation_count: 1, saved_to_gmail: false,
  status: "draft", last_error: null, ...o,
});

function editorApi(over = {}) {
  return {
    loginUrl: "http://api/auth/login",
    replyDrafts: vi.fn().mockResolvedValue([]),
    prompts: vi.fn().mockResolvedValue([
      { id: 1, name: "Short and Direct", instructions: "Be brief", is_default: true, active: true },
      { id: 2, name: "Retired", instructions: "x", is_default: false, active: false },
    ]),
    generateReply: vi.fn().mockResolvedValue(draft()),
    editReplyDraft: vi.fn().mockImplementation(async (id, b) => draft(b)),
    saveReplyToGmail: vi.fn().mockResolvedValue(draft({ saved_to_gmail: true })),
    sendReply: vi.fn().mockResolvedValue(draft({ status: "sent" })),
    discardReplyDraft: vi.fn().mockResolvedValue({ ok: true }),
    ...over,
  };
}

async function open(api, props = {}) {
  render(<ReplyEditor api={api} email={email} onClose={() => {}} {...props} />);
  return screen.findByDisplayValue("Hi, will do."); // opening writes the first suggestion by itself
}

describe("reply editor", () => {
  it("generating shows the reply and recipient but sends nothing", async () => {
    const api = editorApi();
    await open(api);
    expect(screen.getByTestId("reply-to")).toHaveTextContent("Boss <boss@corp.com>");
    expect(screen.getByDisplayValue("Re: Budget")).toBeInTheDocument();
    expect(api.sendReply).not.toHaveBeenCalled();
    expect(api.saveReplyToGmail).not.toHaveBeenCalled();
  });

  it("writes the first suggestion on open with automatic style, no extra step", async () => {
    const api = editorApi();
    await open(api);
    expect(api.generateReply).toHaveBeenCalledTimes(1);
    expect(api.generateReply).toHaveBeenCalledWith({ message_id: "m1", prompt_id: null, tone: null });
  });

  it("offers only active prompts and regenerates with the chosen prompt and tone", async () => {
    const api = editorApi();
    await open(api);
    await userEvent.click(screen.getByText("Style and tone"));
    expect(screen.queryByRole("option", { name: /retired/i })).not.toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("Writing style"), "1");
    await userEvent.selectOptions(screen.getByLabelText("Tone"), "friendlier");
    await userEvent.click(screen.getByRole("button", { name: /regenerate/i }));
    expect(api.generateReply).toHaveBeenLastCalledWith({ message_id: "m1", prompt_id: 1, tone: "friendlier", draft_id: 5 });
  });

  it("offers a retry when the first attempt fails", async () => {
    const api = editorApi({ generateReply: vi.fn().mockRejectedValueOnce(new ApiError(502, "The AI could not write a reply")).mockResolvedValue(draft()) });
    render(<ReplyEditor api={api} email={email} onClose={() => {}} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("could not write");
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByDisplayValue("Hi, will do.")).toBeInTheDocument();
  });

  it("send needs a second, explicit confirmation naming the recipient", async () => {
    const api = editorApi();
    await open(api);
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(api.sendReply).not.toHaveBeenCalled(); // first click only asks
    const dialog = screen.getByRole("alertdialog", { name: /confirm send/i });
    expect(dialog).toHaveTextContent("boss@corp.com");
    await userEvent.click(screen.getByRole("button", { name: "Send now" }));
    expect(api.sendReply).toHaveBeenCalledTimes(1);
    expect(api.sendReply).toHaveBeenCalledWith(5, "Boss <boss@corp.com>");
    expect(await screen.findByText("Reply sent.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Send" })).not.toBeInTheDocument(); // cannot be sent twice
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument(); // no confirmation left on screen
  });

  it("cancelling the confirmation sends nothing", async () => {
    const api = editorApi();
    await open(api);
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(api.sendReply).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Send" })).toBeInTheDocument();
  });

  it("sends what is on screen: edits are saved first", async () => {
    const api = editorApi();
    const box = await open(api);
    await userEvent.clear(box);
    await userEvent.type(box, "My words");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    await userEvent.click(screen.getByRole("button", { name: "Send now" }));
    expect(api.editReplyDraft).toHaveBeenCalledWith(5, { subject: "Re: Budget", body: "My words" });
    const editOrder = api.editReplyDraft.mock.invocationCallOrder[0];
    expect(editOrder).toBeLessThan(api.sendReply.mock.invocationCallOrder[0]);
  });

  it("save draft stores it in Gmail without sending", async () => {
    const api = editorApi();
    await open(api);
    await userEvent.click(screen.getByRole("button", { name: "Save draft" }));
    expect(await screen.findByText(/saved to your gmail drafts/i)).toBeInTheDocument();
    expect(api.saveReplyToGmail).toHaveBeenCalledWith(5);
    expect(api.sendReply).not.toHaveBeenCalled();
  });

  it("regenerate refreshes the same draft, and asks before replacing the user's edits", async () => {
    const api = editorApi({ generateReply: vi.fn().mockResolvedValueOnce(draft()).mockResolvedValue(draft({ body: "Second try", generation_count: 2 })) });
    const box = await open(api);
    await userEvent.click(screen.getByRole("button", { name: "Regenerate" }));
    expect(await screen.findByDisplayValue("Second try")).toBeInTheDocument();
    expect(api.generateReply).toHaveBeenLastCalledWith(expect.objectContaining({ draft_id: 5 }));

    await userEvent.type(screen.getByDisplayValue("Second try"), " edited");
    await userEvent.click(screen.getByRole("button", { name: "Regenerate" }));
    expect(api.generateReply).toHaveBeenCalledTimes(2); // not yet: it asked first
    await userEvent.click(screen.getByRole("button", { name: /keep my edits/i }));
    expect(screen.getByDisplayValue("Second try edited")).toBeInTheDocument();
    expect(box).toBeDefined();
  });

  it("shows where the style came from", async () => {
    const api = editorApi({ generateReply: vi.fn().mockResolvedValue(draft({ guidance_source: "prompt", prompt_name: "Client" })) });
    await open(api);
    expect(screen.getByText(/Prompt: Client/)).toBeInTheDocument();
  });

  it("explains how to grant the missing Gmail permission", async () => {
    const api = editorApi({ sendReply: vi.fn().mockRejectedValue(new ApiError(403, "Gmail permission to create drafts and send is missing.")) });
    await open(api);
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    await userEvent.click(screen.getByRole("button", { name: "Send now" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/permission/i);
    expect(screen.getByRole("link", { name: /sign in again/i })).toHaveAttribute("href", "http://api/auth/login");
    expect(screen.getByRole("button", { name: "Send" })).toBeInTheDocument(); // still editable, nothing lost
  });

  it("resumes an unsent draft instead of generating again", async () => {
    const api = editorApi({ replyDrafts: vi.fn().mockResolvedValue([draft({ body: "Saved earlier" })]) });
    render(<ReplyEditor api={api} email={email} onClose={() => {}} />);
    expect(await screen.findByDisplayValue("Saved earlier")).toBeInTheDocument();
    expect(api.generateReply).not.toHaveBeenCalled();
  });
});

describe("prompt management", () => {
  const P = (o) => ({ id: 1, name: "Client", instructions: "Be formal", is_default: false, active: true, ...o });
  const mgr = (list = [P()], over = {}) => ({
    prompts: vi.fn().mockResolvedValue(list),
    createPrompt: vi.fn().mockResolvedValue(P({ id: 9 })),
    updatePrompt: vi.fn().mockResolvedValue(P()),
    deletePrompt: vi.fn().mockResolvedValue({ ok: true }),
    ...over,
  });

  it("lists prompts and marks the default", async () => {
    render(<PromptManager api={mgr([P(), P({ id: 2, name: "Team", is_default: true })])} />);
    expect(await screen.findByText("Client")).toBeInTheDocument();
    expect(screen.getByText("Default")).toBeInTheDocument();
  });

  it("creates a prompt, optionally from an example the user can change", async () => {
    const api = mgr([]);
    render(<PromptManager api={api} />);
    await userEvent.click(await screen.findByRole("button", { name: "Add prompt" }));
    await userEvent.click(screen.getByRole("button", { name: "Short and Direct" }));
    await userEvent.type(screen.getByLabelText(/prompt name/i), " v2");
    await userEvent.click(screen.getByRole("button", { name: "Save prompt" }));
    expect(api.createPrompt).toHaveBeenCalledWith({
      name: "Short and Direct v2",
      instructions: "Generate brief responses that communicate the main message without unnecessary explanations.",
    });
  });

  it("will not save a prompt without a name and instructions", async () => {
    render(<PromptManager api={mgr([])} />);
    await userEvent.click(await screen.findByRole("button", { name: "Add prompt" }));
    expect(screen.getByRole("button", { name: "Save prompt" })).toBeDisabled();
  });

  it("edits, sets the default, toggles active", async () => {
    const api = mgr();
    render(<PromptManager api={api} />);
    await userEvent.click(await screen.findByRole("button", { name: "Make default" }));
    expect(api.updatePrompt).toHaveBeenCalledWith(1, { is_default: true });
    await userEvent.click(screen.getByRole("checkbox", { name: /active: client/i }));
    expect(api.updatePrompt).toHaveBeenCalledWith(1, { active: false });
    await userEvent.click(screen.getByRole("button", { name: "Edit Client" }));
    const instr = screen.getByLabelText(/instructions for the ai/i);
    await userEvent.clear(instr);
    await userEvent.type(instr, "Be warm");
    await userEvent.click(screen.getByRole("button", { name: "Save prompt" }));
    expect(api.updatePrompt).toHaveBeenCalledWith(1, { name: "Client", instructions: "Be warm" });
  });

  it("asks before deleting", async () => {
    const api = mgr();
    render(<PromptManager api={api} />);
    await userEvent.click(await screen.findByRole("button", { name: "Delete Client" }));
    expect(api.deletePrompt).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Yes, delete" }));
    await waitFor(() => expect(api.deletePrompt).toHaveBeenCalledWith(1));
  });

  it("shows the server's reason, e.g. a duplicate name", async () => {
    const api = mgr([], { createPrompt: vi.fn().mockRejectedValue(new ApiError(409, "You already have a prompt with that name")) });
    render(<PromptManager api={api} />);
    await userEvent.click(await screen.findByRole("button", { name: "Add prompt" }));
    await userEvent.click(screen.getByRole("button", { name: "Client Communication" }));
    await userEvent.click(screen.getByRole("button", { name: "Save prompt" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("already have a prompt");
  });
});

describe("personal writing style", () => {
  const PROFILE = {
    formality: "professional", tone: "friendly and direct", greetings: ["Hi"], closings: ["Best regards"], signature: "first name",
    length: "short", avg_words: 42, directness: "direct", politeness: "polite", vocabulary: "plain", bullets: "sometimes",
    formatting: "short paragraphs", audience_notes: [{ audience: "manager", note: "more formal" }],
  };
  const S = (o) => ({ enabled: true, status: "ready", profile: PROFILE, user_edited: false, sample_count: 12, analyzed_at: new Date().toISOString(), last_error: null, ...o });
  const styleApi = (state, over = {}) => ({
    style: vi.fn().mockResolvedValue(state),
    updateStyle: vi.fn().mockImplementation(async (b) => S({ ...state, ...(b.enabled !== undefined ? { enabled: b.enabled } : {}) })),
    analyzeStyle: vi.fn().mockResolvedValue(S()),
    resetStyle: vi.fn().mockResolvedValue(S({ status: "none", profile: null })),
    ...over,
  });

  it("is off by default and offers no analysis until the user opts in", async () => {
    const api = styleApi(S({ enabled: false, status: "none", profile: null }));
    render(<WritingStyle api={api} />);
    expect(await screen.findByText(/nothing from your sent mail is read/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /analyse sent emails/i })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("checkbox", { name: /learn my writing style/i }));
    expect(api.updateStyle).toHaveBeenCalledWith({ enabled: true });
    expect(api.analyzeStyle).not.toHaveBeenCalled(); // turning it on does not read mail by itself
  });

  it("analyses on request and shows what was learned", async () => {
    const api = styleApi(S({ status: "none", profile: null }));
    render(<WritingStyle api={api} />);
    await userEvent.click(await screen.findByRole("button", { name: /analyse sent emails/i }));
    expect(api.analyzeStyle).toHaveBeenCalled();
    expect(await screen.findByText("Best regards")).toBeInTheDocument();
    expect(screen.getByText(/about 42 words/)).toBeInTheDocument();
    expect(screen.getByText("more formal")).toBeInTheDocument(); // audience note
    expect(screen.getByText(/learned from 12 sent emails/i)).toBeInTheDocument();
  });

  it("lets the user edit the learned preferences", async () => {
    const api = styleApi(S());
    render(<WritingStyle api={api} />);
    await userEvent.click(await screen.findByRole("button", { name: "Edit preferences" }));
    await userEvent.selectOptions(screen.getByLabelText("Formality"), "casual");
    const greet = screen.getByLabelText(/greetings/i);
    await userEvent.clear(greet);
    await userEvent.type(greet, "Hey, Hi");
    await userEvent.click(screen.getByRole("button", { name: "Save preferences" }));
    const sent = api.updateStyle.mock.calls[0][0].profile;
    expect(sent).toMatchObject({ formality: "casual", greetings: ["Hey", "Hi"], closings: ["Best regards"] });
    expect(sent).not.toHaveProperty("avg_words");
  });

  it("asks before resetting", async () => {
    const api = styleApi(S());
    render(<WritingStyle api={api} />);
    await userEvent.click(await screen.findByRole("button", { name: "Reset profile" }));
    expect(api.resetStyle).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Reset" }));
    await waitFor(() => expect(api.resetStyle).toHaveBeenCalled());
  });

  it("reports why learning failed", async () => {
    const api = styleApi(S({ status: "none", profile: null }), { analyzeStyle: vi.fn().mockRejectedValue(new ApiError(422, "Only 1 usable sent email(s) found; at least 3 are needed.")) });
    render(<WritingStyle api={api} />);
    await userEvent.click(await screen.findByRole("button", { name: /analyse sent emails/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent("at least 3");
  });
});
