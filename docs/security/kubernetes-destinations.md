# Kubernetes destination policy

Every `K8sClient` constructor validates `K8sAuthHeaders` before decoding certificates,
creating temporary certificate files, creating TLS contexts or initializing transports.
This includes A2A decrypted payloads, REST headers and the `K8sClient.new()` factory.
Encryption protects credentials in transit; it does not authorize the destination.
The client keeps a copy of the validated headers so subsequent changes to the caller's
model cannot change its destination.

`ALLOWED_K8S_DOMAINS` is server configuration. Unknown fields in decrypted payloads
are ignored and cannot override it. An empty allowlist or one containing blank
entries rejects all destinations.
The shared validator requires HTTPS and an exact hostname or a subdomain separated
by a dot, preventing lookalikes such as `deceptiveexample.com` from matching
`example.com`. It also rejects userinfo, whitespace/control characters, backslashes,
queries, fragments and invalid ports in the cluster base URL. These restrictions
avoid ambiguous parsing across `urllib.parse`, aiohttp/yarl and urllib3. HTTPS
endpoints with explicit ports and path prefixes remain supported.

Both aiohttp request paths (resource pagination and pod logs) disable redirects and
report non-200 responses through `K8sClientError`. The Kubernetes dynamic client uses
an urllib3 retry policy with zero redirects and retains its default failure retry
budget. Discovery and resource requests return 3xx through Kubernetes' normal
`ApiException` handling without following `Location`. Even redirects to another
allowed hostname are rejected. REST retains its HTTP 422 validation convention;
A2A retains its `InternalError` convention. This also prevents A2A from accepting
HTTP cluster destinations and sending cluster credentials over plaintext HTTP.

## Deployment requirements and remaining limits

The policy authorizes hostnames, including all their subdomains. Configure narrowly
scoped domains controlled by trusted cluster operators; avoid shared domains whose
subdomains can be claimed by untrusted parties. An allowed hostname alone does not
prove that the destination is a Kubernetes API server or that the caller owns it.

The application does not resolve and pin destination IP addresses, enforce an IP
allowlist, or restrict valid HTTPS ports. An allowed name can resolve to a private,
loopback or link-local address, or change addresses through DNS rebinding. TLS CA
data is caller-supplied and therefore is not a substitute for server destination
authorization. Private cluster control planes are legitimate destinations and are
deliberately not blanket-blocked.

Enforce outbound address and port restrictions at the network boundary (for example,
an egress gateway/firewall and applicable Kubernetes network policies). Permit the
required cluster control planes and explicitly required service dependencies, while
denying access to unrelated internal services and cloud metadata endpoints. Apply
equivalent restrictions to any server-configured outbound proxy and its DNS
resolution. DNS and proxy behavior cannot be secured by an initial URL check alone.

No redirect-following gap remains in the two aiohttp paths or the current Kubernetes
dynamic-client transport. These changes do not audit or authorize other outbound
service integrations, nor do they restrict what an authorized Kubernetes API server
can do behind its own resource/proxy endpoints. Review those separately where exposed.

Regression tests use synthetic credentials, mocked certificate IO and mocked
transports; they do not establish the deployment's effective DNS or egress policy.
