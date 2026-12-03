---
name: product-copy
description: Write or revise text that a product shows its users (landing pages, store listings, emails, app screens, error messages, lessons, and prompts whose output users read) so that it does not read as machine-written. Use whenever you write or change user-facing copy in the Mandarin app, Stoic or a HoldCo site or listing, or a prompt that generates such text. Not for agent status replies, READMEs or internal documents.
---

# Product copy

Text that users read is written in two passes. In a test on 32 pieces of the user's own copy, this procedure cut machine-writing habits by 40% to 47% against a single pass, and blind judges preferred the result. A single pass with the standard below cut them by about 30%. A list of banned words did nothing measurable.

## Procedure

1. Collect the facts first. Write down what the reader gets, what it costs, the limits that affect them and what they do next, plus any real words customers have used. If you have only a one-line brief, stop and get facts: a thin brief produces generic claims, and no instruction repairs that.
2. Draft the text for the surface from those facts.
3. Edit in a fresh context. Start a new agent or a new model call that has never seen your notes. Give it only the surface, the reader, the draft and the standard below, and ask it to rewrite the draft to the standard while keeping every fact the reader needs. Use a frontier model for this pass. In the test, small models (Haiku, Luna) did not respond to the standard.
4. Check the result against the facts. In the test the edit pass left out between half a fact and one fact per piece. Put back anything the reader needs to decide or act.
5. When the text is generated at run time by a prompt, apply the standard to the prompt's instructions and read twenty real outputs before shipping. A prompt that asks for six tracked values in one message will produce a questionnaire whatever the style instruction says.

## The standard

The reader is a customer or user. They have never seen the code, the database, the plan or the conversation in which this product was built, and they do not care how it was made. They came with a problem of their own and will give this text a few seconds.

Use their words. Name things the way they would name them to a friend: what they see, what they get, what it costs, what to do next. A word that comes from the schema, the pipeline, the test plan or your own notes is a word the reader has never heard, so say what it means for them or leave it out. Leave out how the product was built, tested, reviewed or launched.

Say each thing in a whole sentence you could speak aloud to that person across a counter, with a person doing something in everyday words. "One size fits everyone, and you can adjust the strap at the back" is a sentence a person says. "One size. The snapback adjusts." is a model imitating an advertisement. Fragments set in a row, stacked nouns and invented names for plans or features all read that way.

Give the reader one reason to care before any list, and make it a fact no competitor could print unchanged: a number, a named thing, what happens next. Say it once. Repeating a reassurance, announcing your own honesty and defending against claims nobody made each cost trust. When there is a real limit, state it once in plain words, where it matters, together with what the reader can do.

When something fails, say what happened in the reader's terms and what they can do now.

When you write as an assistant to one person about their own life, sound like someone who knows them. Ask one question at a time, use their words for their own life, and write plain paragraphs. Reciting their records, dates and counts back at them, or handing them a verdict about what they really want, sounds like a dashboard.

Fit the surface: a button is two words, an error is a sentence or two, an email is a few short paragraphs. Do not make up for all this by going terse or clever.

## Measuring

`/opt/projects/out/proactive-2026-12-02/llm-isms/scripts/label_texts.py --register copy` labels any JSON Lines file of texts against the copy codebook. The baseline on 2026-12-02 was 22.3 flagged habits per 1,000 words for the user's product copy and 2.6 for human-written product pages from before 2022.
