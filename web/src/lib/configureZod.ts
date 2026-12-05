import { z } from "zod/v4";

// MCP Apps can disallow eval. Set this before the SDK constructs its schemas.
z.config({ jitless: true });
