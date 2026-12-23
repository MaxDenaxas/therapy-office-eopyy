import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import type { ReactElement } from "react";
import { createMemoryRouter, RouterProvider, type RouteObject } from "react-router";

interface Options {
  /** Initial location of the memory router. */
  route?: string;
  /** Route table; by default `ui` is rendered for every path. */
  routes?: RouteObject[];
  queryClient?: QueryClient;
}

/** A client for tests: no retries, no garbage collection delay surprises. */
export function createTestQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: { retry: false, gcTime: Infinity },
      mutations: { retry: false },
    },
  });
}

/**
 * Render `ui` (or a route table) inside a fresh QueryClient and a memory data router.
 * Later steps wrap the session provider here as well.
 */
export function renderWithProviders(ui: ReactElement | null, options: Options = {}) {
  const queryClient = options.queryClient ?? createTestQueryClient();
  const routes = options.routes ?? [{ path: "*", element: ui }];
  const router = createMemoryRouter(routes, { initialEntries: [options.route ?? "/"] });
  const result = render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return { ...result, router, queryClient };
}
