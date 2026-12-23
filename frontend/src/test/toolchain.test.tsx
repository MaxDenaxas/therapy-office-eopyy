import { useQuery } from "@tanstack/react-query";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Link, Outlet, useParams } from "react-router";
import { describe, expect, it } from "vitest";
import { createMockApi } from "./mockApi";
import { renderWithProviders } from "./render";

// Proves, under the installed TypeScript 7 / Vite 8 / Vitest 5 toolchain, that React Router's
// data router, TanStack Query, user-event and the mock API work together. Not application tests.

function Layout() {
  return (
    <div>
      <Link to="/settings/therapists">Θεραπευτές</Link>
      <Link to="/settings/therapy-types">Είδη θεραπειών</Link>
      <Outlet />
    </div>
  );
}

function List() {
  const { kind } = useParams<{ kind: string }>();
  const query = useQuery({
    queryKey: [kind],
    queryFn: async () => {
      const response = await fetch(`/api/${kind}`);
      if (!response.ok) throw new Error("failed");
      return (await response.json()) as { items: { id: number; name: string }[] };
    },
  });
  if (query.isPending) return <p>Φόρτωση…</p>;
  if (query.isError) return <p role="alert">Σφάλμα</p>;
  return (
    <ul aria-label={kind}>
      {query.data.items.map((item) => (
        <li key={item.id}>{item.name}</li>
      ))}
    </ul>
  );
}

const routes = [
  {
    path: "/",
    element: <Layout />,
    children: [{ path: "settings/:kind", element: <List /> }],
  },
];

describe("toolchain: React Router + TanStack Query + user-event + mockApi", () => {
  it("navigates between data-router routes and loads each through Query", async () => {
    const api = createMockApi()
      .on("GET", "/api/therapists", { body: { items: [{ id: 1, name: "Θεραπευτής Δοκιμής Α" }] } })
      .on("GET", "/api/therapy-types", { body: { items: [{ id: 7, name: "Τύπος Δοκιμής" }] } })
      .install();
    const user = userEvent.setup();
    const { router } = renderWithProviders(null, { routes, route: "/settings/therapists" });

    expect(screen.getByText("Φόρτωση…")).toBeInTheDocument();
    expect(await screen.findByText("Θεραπευτής Δοκιμής Α")).toBeInTheDocument();

    await user.click(screen.getByRole("link", { name: "Είδη θεραπειών" }));

    expect(await screen.findByText("Τύπος Δοκιμής")).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/settings/therapy-types");
    expect(api.requests.map((r) => r.path)).toEqual(["/api/therapists", "/api/therapy-types"]);
  });

  it("shows the error state when the request fails (test client does not retry)", async () => {
    createMockApi().on("GET", "/api/therapists", { status: 500, body: { code: "internal_error" } }).install();
    renderWithProviders(null, { routes, route: "/settings/therapists" });
    expect(await screen.findByRole("alert")).toHaveTextContent("Σφάλμα");
  });
});
