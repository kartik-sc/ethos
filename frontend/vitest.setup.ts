import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach, beforeEach } from "vitest";

import { setCsrfToken } from "@/lib/api";

// Writes carry a CSRF token. Seeding one keeps component tests from also fetching a session.
beforeEach(() => setCsrfToken("test-csrf-token"));
afterEach(() => cleanup());
