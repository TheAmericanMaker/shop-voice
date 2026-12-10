# Submission readiness — Shop Voice

> **Archived:** drafts for a hackathon entry that was never submitted; kept as a historical record.

**Draft; not submitted. Rules checked September 22, 2026.**

Primary track: **Alexa+ — simulated-experience path**. Mini challenge: **AWS Builder**. The repository was private at the time.

## Verified requirements

| Requirement | Action / source |
|---|---|
| Submission closes October 23, 2026 at noon Pacific / 3 p.m. Eastern | [Official rules, §1](https://amazonappdev2026.devpost.com/rules). Target submission a day earlier. |
| Simulated Alexa+ is allowed without an Alexa deployment, MCP server, or runtime-technology hook | Rules, Alexa+ submission requirements: include simulation source and show it functioning in the video. |
| GitHub repository may be private | Rules: share with `testing@devpost.com` and `chris-trag`, `knmeiss`, `giolaq`, `anishamalde`, `mosesroth`, `emersonsklar`. No invitations have been sent by this work. |
| Invitations expire after seven days | [Official FAQ](https://amazonappdev2026.devpost.com/details/faqs): invite near submission and verify acceptance; re-send expired invitations. Do not invite weeks early. |
| Demo video must be publicly visible on YouTube or Vimeo; target less than three minutes | Rules, demonstration video requirements. Narration-only screen capture is suitable; camera footage is not required. Public upload remains an explicit approval gate. |
| English submission materials; working setup instructions | Rules, Language and Functionality requirements. See [judge instructions](JUDGING.md). |
| Required Product Feedback for each tool/API/SDK | Five questions in rules; [draft answers](PRODUCT_FEEDBACK.md). Separate from the optional [friction log](../../../FRICTION_LOG.md). |
| AWS Builder | Identify this mini challenge on the form and describe AWS services in Product Feedback. Bedrock and Strands are already integrated; no additional service is needed merely for eligibility. |
| Keep the project available for judging through November 20, 2026 | Rules, Judging Period and testing-access requirements. Preserve judge repository access and the video. |

Recheck the rules and FAQ within 48 hours of submission. The rules include a September 16 repository-requirements update. These links and quoted requirements are a dated snapshot, not a guarantee against later changes.

## Draft package

- [Judge instructions](JUDGING.md): offline setup and exact workflow; optional live mode clearly separated.
- [Story](STORY.md): draft project description; not yet pasted into Devpost.
- [Product Feedback](PRODUCT_FEEDBACK.md): required five-question format plus AWS Builder answer and optional feature requests.
- [Video script](VIDEO_SCRIPT.md): narration and capture plan; not a finished video.
- [Friction log](../../../FRICTION_LOG.md): retained observations in the six requested fields.

## Acceptance and release gates

**September 22:** repeated Nova Lite interpretation passed only 3 of 12 supported-input trials; six safe refusals/disagreements and three formatting failures block live reliability acceptance. The [trial record](../../../evidence/live-interpretation-reliability-2026-09-22.json) is a small sample, not a statistical estimate. A separate [live Stop trial](../../../evidence/live-stop-2026-09-22.json) passed, with no claim about cloud-side cancellation or billing. Independent specification and quality reviews approved these new records.

- Offline tests and real-browser recovery are evidence for the deterministic mode, not live-model reliability.
- The initial live record is [September 11 bounded evidence](../../../evidence/live-http-2026-09-11.json). Subsequent tests exposed inconsistent model intent and Markdown-fenced output on valid requests. Do not market the single successful sequence as a reliability guarantee.
- Capture each video beat against a known source revision. Label offline versus Bedrock mode visibly. Do not substitute an offline run for a failed live run without that disclosure.
- Approval binds the displayed draft and exact proposal/session to fresh state. Draft intake occurs before approval; it is not an accepted job. Procurement tasks do not increase inventory.
- Browser speech capture is experimental; noisy-shop or hands-free performance has not been verified. A physical trial still requires the operator.
- No native Alexa deployment, AgentCore integration, real purchasing, external message delivery, multi-tenant authentication, or production operations is claimed.

## Remaining owner decisions/actions

Autonomous work can prepare code, tests, evidence, narration drafts and assets. Authentication is not by itself a reason to make the owner perform every step, but the following gates need their participation or explicit approval:

1. Perform the actual microphone/noisy-shop trial on the intended device.
2. Confirm entrant/team details and attestations; verify Devpost registration before submitting.
3. Approve final public-facing claims, narration and video.
4. Authorize public video upload and private judge-access invitations near submission.
5. Approve the final submission. Do not change repository visibility by default.

The optional AWS credit request was previously acknowledged; redemption/delivery is not confirmed here. Avoid duplicate requests without checking the existing status. Rules list October 21 at noon Pacific as the credits-form cutoff.
