import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { SimClock } from "../components/SimClock";
import { useSimStore } from "../stores/simStore";
import { parseSimTime } from "../utils/simTime";

afterEach(cleanup);

it.each([
  "2024-06-15T10:00:00Z",
  "2024-06-15T12:00:00+02:00",
  "2024-06-15T03:00:00-07:00",
  "2024-06-15T10:00:00",
])("labels the same UTC clock instant for %s", (simTime) => {
  expect(parseSimTime(simTime).toISOString()).toBe("2024-06-15T10:00:00.000Z");
  useSimStore.setState({ status: { ...useSimStore.getState().status, sim_time: simTime, day_number: 1, tick_count: 1 } });
  render(<SimClock />);
  expect(screen.getByText(/10:00 UTC/)).toBeInTheDocument();
});
