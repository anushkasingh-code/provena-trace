\# 0001. The LLM never decides the verdict



\*\*Status:\*\* Accepted



\## Context



Provena judges claims using web evidence. The usual approach is to hand the retrieved text to an LLM and ask it for a verdict. That makes the verdict a black box: it can't be unit tested, it can change between runs, and it tends to treat many agreeing pages as strong evidence even when they are copies of one origin, which is the exact failure Provena exists to fix.



\## Decision



The LLM only does language tasks: checking whether a claim is checkable (triage) and reading each origin cluster to report its stance (supports, refutes, or not relevant) with the passage that proves it.



The verdict itself is computed by ordinary code that applies fixed rules to those stances and to the origin clusters:



1\. Count independent origins, never raw links.

2\. A single origin counts only if it is the direct authority on that exact claim, and is labelled "single origin".

3\. Self-reported claims are not independent confirmation.

4\. Vague or unverifiable claims get no verdict.



Each stored verdict records which rule produced it.



\## Consequences



\*\*Gained\*\*

\- Verdict logic can be unit tested with plain inputs and outputs.

\- Every verdict can be explained by pointing to a rule and the clusters behind it.

\- Behaviour is stable: the same stances always give the same verdict.

\- Errors can be located: wrong stance (LLM), wrong clustering (MinHash) or wrong rule (code).



\*\*Given up\*\*

\- Less flexibility. A model might reason well about an edge case that the rules don't cover.

\- The rules are written by hand and need tuning against labelled data.

\- Judging "direct authority" is difficult to automate, so early versions will rely on simple, visible heuristics and will sometimes return `INSUFFICIENT` when a human would decide.

