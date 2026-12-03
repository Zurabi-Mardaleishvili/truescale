# Glossary

| Term | Meaning |
|---|---|
| **AR** | Augmented reality: the Fit Box placed in your room through the phone's camera. `<model-viewer>` uses WebXR or Scene Viewer on Android and Quick Look on iPhone. |
| **`ar-scale="fixed"`** | A `<model-viewer>` setting that stops users from pinching the object to another size in AR. Always set, because the point is 1:1 scale. |
| **Assumed order** | An unlabelled "a × b × c" size read as width × depth × height. The trace says the order was assumed. |
| **Caddy** | The web server in front of the production backend, in its own Docker container on EC2. It gets an HTTPS certificate from Let's Encrypt by itself and passes requests to the backend, streaming the trace line by line (`flush_interval -1`). See [deployment.md](deployment.md). |
| **Candidate** | One dimension value considered by the pipeline: an axis, a value in mm, the method that found it, a verbatim evidence quote and its source URL. The evidence panel lists them. |
| **Canonical URL** | The pasted URL normalised (e.g. tracking parameters removed) so that two links to the same page match. Used for reuse and replay. |
| **Category norms** | Plausible size ranges per product category (`category_norms` table), used to catch unit mistakes and packed sizes. |
| **Checkpoint / checkpointer** | LangGraph's saved graph state in Postgres (`AsyncPostgresSaver`). It lets a scan pause for the user and resume later. |
| **Confidence** | A score from 0 to 1 computed from the weakest source and fixed adjustments, never from a model's own opinion. Levels: high ≥ 0.85, medium ≥ 0.60, low below ([dimension-pipeline.md](dimension-pipeline.md#confidence-score)). |
| **Confirmation** | A size a user confirmed, kept in the `confirmations` table and reused for the same page or model number. |
| **Deterministic first** | The rule that parsers which cost nothing run before any AI model, and a model is called only when they don't find enough. |
| **Dimension drawing / diagram** | A product image with sizes printed on it. Read by Sol vision when `ENABLE_DIAGRAM_READER` is on (method `diagram`). |
| **EC2** | Amazon's virtual servers. The production backend runs on one EC2 instance (`t3.small`, Ubuntu 24.04) in Singapore. |
| **Elastic IP** | A fixed public IP address on AWS. Without it, an EC2 instance gets a new address every time it stops. Ours is `56.228.100.236`. |
| **Evidence** | The verbatim text a value came from. Also the confirm form's panel that lists every candidate and its source. |
| **Fit Box** | A see-through box or cylinder of the product's confirmed outer size, as a GLB. It is the guaranteed result of every scan. |
| **Fixture** | A saved store page in `eval/fixtures/`, used by tests and the evaluation instead of fetching the store. |
| **GLB** | Binary glTF, the 3D file format used for the Fit Box and the 3D model. Units are metres, Y is up. |
| **GTIN / MPN / SKU** | Product identifiers. GTIN is the barcode number (EAN/UPC). MPN is the manufacturer's part number. SKU is a store's own number. GTIN, MPN and model number identify a product across stores; SKU doesn't. |
| **human_confirm** | The graph node that pauses the scan with LangGraph's `interrupt()` until the user confirms the size. |
| **Identity** | What the page says the product is: brand, model, MPN, GTIN, SKU. |
| **Interrupt** | LangGraph's pause: the graph saves a checkpoint and stops, then resumes with `Command(resume=...)`. |
| **Luna** | `gpt-6-luna`, the small OpenAI model: page reading, packed-size judge, category classifier, 3D photo pick. |
| **Match (exact / likely / uncertain)** | The research agent's judgement of whether a source describes the same product and variant. Uncertain values are never used automatically. |
| **NDJSON** | Newline-delimited JSON: one JSON object per line. The two POST endpoints stream it. |
| **Packed size** | The size of the shipping box or flat pack, not the assembled product. A common trap that the parsers and the verifier watch for. |
| **Recall** | Reusing an earlier confirmed size for the same canonical URL or product identifier. |
| **Replay mode** | Streaming a recorded demo scan with its original timing instead of running the graph (`?replay=1` or `DEMO_REPLAY_ONLY`). |
| **Rescan** | A scan that ignores earlier confirmations and measures again ("Measure again" on the confirm form). |
| **Research agent** | The `research_agent` node: Sol with web search, looking for the sides the page didn't give. |
| **Research round** | One run of the research agent. At most 2 per scan. A second one happens only when the verifier rejected something specific. |
| **Security group** | The EC2 instance's firewall rules. Ours allow SSH (22) from the developer's IP only, and HTTP (80) and HTTPS (443) from anywhere. |
| **Session pooler** | Supabase's connection pooler in session mode. Its connection string is `DATABASE_URL`. |
| **Sol** | `gpt-6.1-sol`, the larger OpenAI model: research agent, same-product judge, dimension-drawing reader. |
| **sslip.io** | A free DNS service that maps a name to the IP written in it: `56-228-100-236.sslip.io` points to `56.228.100.236`. It gives the backend a host name for HTTPS without buying a domain. |
| **SSRF** | Server-side request forgery: tricking a server into fetching internal addresses. `safe_fetch` and the browser proxy block it ([cost-and-safety.md](cost-and-safety.md#fetching-user-urls-safely-ssrf)). |
| **Stretch** | How far a generated 3D model had to be scaled unevenly to fit the confirmed size. Over 15% warns; over 25% is rejected. |
| **Trace / trace event** | One step of a scan, as shown live in the browser and saved in `trace_events`. |
| **TRELLIS.2** | The image-to-3D model on a Hugging Face Space that generates the automatic 3D model. |
| **Verifier** | The graph node that checks every chosen value: quote, conversion, identifier, packed size, conflicts, norms. It computes the confidence. |
| **ZeroGPU** | Hugging Face's shared GPUs for Spaces, with a daily per-account quota of GPU time. |
