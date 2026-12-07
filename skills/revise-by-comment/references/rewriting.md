# Rewriting a section the author says reads badly

Comments such as "the flow is bad", "too defensive", "rewrite this introduction" ask for more
than line edits. The usual failure is to polish sentences while leaving the argument in the
same broken order, or to "tighten" the prose into a string of short declarative sentences that
reads like a list. Work top-down instead.

If an academic-writing or humanizer skill is available in the session, use it for the
sentence-level pass. The steps here are about structure, which such skills do not cover.

## 1. Plan the paragraphs before writing any of them

Write one or two theme sentences for each paragraph: the sentences that carry its point. Read
only those, in order. They should tell the whole story of the section, and each should make the
reader want the next. If two theme sentences could swap places without harm, the order is not
doing any work yet.

For an introduction, a line of argument that usually holds up:

1. What is established, and the assumption it rests on.
2. What that assumption leaves out, and why it matters. End on the question the paper asks.
3. The question stated precisely: the setting, what is fixed, what counts as success.
4. The approach, in the reader's terms.
5. What makes it hard.
6. The results, each stated in words before any theorem number.
7. Scope: what is assumed and what is not claimed. One paragraph.
8. Organization.

Then write each paragraph so that its first sentence is the theme sentence and its last
sentence hands over to the next paragraph.

Put the theme-sentence list in your reply. It lets the author judge the structure in ten
seconds, and it is the cheapest place for them to redirect you.

## 2. Move defensive content out of the argument

Revised papers collect sentences written to pre-empt a reviewer: disclaimers ("we do not claim
that..."), repeated scope statements, clarifications of things nobody would misread ("note that
this is not a typo"). Each one interrupts the argument to answer a question the
reader has not asked.

- Collect the ones that state a real limit into a single scope or limitations paragraph.
- Delete the ones that only repeat.
- Keep anything a reviewer explicitly asked for, in compressed form, and say in your reply
  which commitments you kept and where they now live. The author has to defend those to the
  reviewer and must be able to find them.

## 3. Use plain words until a term is needed

- Describe the idea in ordinary words first; introduce the technical term at the point where
  the paper starts to use it. "The error shrinks in proportion to the square root of the sample
  size, a rate known as root-n consistency" serves a mixed audience better than opening with
  "a root-n consistent estimator".
- Do not stack several undefined terms in one sentence.
- Use the field's own word for a thing. A near-synonym that the related literature does not
  use ("framework" for what everyone else calls an algorithm) reads as either imprecise or as meaning something else.
  When unsure, check how the papers in the bibliography phrase it.
- Use one name for one object throughout.

## 4. Keep the logic visible in the sentences

- A run of short sentences with no connectives hides the reasoning. Where one sentence follows
  from another, say so with the word that fits: because, so, but, however, instead.
- Do not swing to the other extreme. A sentence that chains three or four clauses past thirty
  words should be split.
- Prefer verbs to noun stacks, and the concrete statement to the abstract one.

## 5. Put material where readers look for it

- How the paper differs from prior work belongs in Related Work. The introduction can say in a
  sentence what is new.
- Define a symbol where it is first used, inside the definition if there is one, not in a
  later "for convenience, let...".
- An aside that interrupts a derivation becomes a remark at the end of the subsection.
- Delete lead-ins that say nothing: "Formally, such objects are defined as follows."

## 6. Change the prose, not the content

- Every citation, theorem reference, number and stated result survives. Run `check_tex.py`
  afterwards: a citation key that became uncited shows up in its INFO line. Either put the
  citation where the claim now lives or tell the author it dropped out.
- When you restate a result in words, re-read the formal statement first. A plain-language
  version that is slightly wrong is worse than the jargon.
- Do not strengthen claims. "We give a complete answer" is right for a necessary-and-sufficient
  theorem and wrong for a sufficient condition.

## 7. Take the author's wording seriously

When the author proposes a sentence, use it. Correct only real errors, such as grammar or a
mismatch with the title or the notation, and name each correction so they can overrule it.
Their wording carries choices about emphasis that you cannot see.

After one whole-section rewrite, ask for comments on individual paragraphs if it still falls
short. Rewriting the whole section a third time usually trades one set of problems for another.

## What to put in the reply

- The theme-sentence list.
- What was cut or compressed, and what was kept on purpose and why.
- Any citation that moved, and any sentence about cited work that the author should confirm.
- The rough length change if the section grew or shrank noticeably, since page limits matter.
