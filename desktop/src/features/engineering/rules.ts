import type { Step } from "./flow";

export function identifier(name: string) {
  return '"' + name.replaceAll('"', '""') + '"';
}

// Emit editable SQL. Only flows.run can validate and execute it.
export function keyExceptions(node: Step, cardinality: "one" | "many", amount?: [string, string]) {
  const keys = node.keys.map((_, i) => "k" + i);
  const groups = node.inputs.map((input, j) => {
    const fields = node.keys.map((pair) => identifier(pair[j]));
    const projection = fields.map((field, i) => field + " AS " + keys[i]);
    const sum = amount
      ? ", SUM(" + identifier(amount[j]) + ") AS total, COUNT(" + identifier(amount[j]) + ") AS known"
      : "";
    return (
      (j ? "rhs" : "lhs") +
      " AS (\n  SELECT " +
      projection.join(", ") +
      ", COUNT(*) AS n" +
      sum +
      "\n  FROM " +
      identifier(input) +
      "\n  GROUP BY " +
      fields.join(", ") +
      "\n)"
    );
  });
  const exceptions = ["a.n IS NULL", "b.n IS NULL", "a.n > 1"];
  if (cardinality === "one") exceptions.push("b.n > 1");
  if (amount) exceptions.push("a.known <> a.n", "b.known <> b.n", "a.total <> b.total");
  return (
    "WITH " +
    groups.join(",\n") +
    "\nSELECT " +
    keys.join(", ") +
    ", a.n AS left_rows, b.n AS right_rows" +
    (amount ? ", a.total AS left_amount, b.total AS right_amount" : "") +
    "\nFROM lhs a FULL OUTER JOIN rhs b USING (" +
    keys.join(", ") +
    ")\nWHERE " +
    exceptions.join("\n   OR ")
  );
}

type Field = { name: string; type: string };
export function joinQuery(node: Step, left: Field[], right: Field[], how: "LEFT" | "INNER" | "FULL OUTER") {
  const names = new Set(left.map((c) => c.name.toLowerCase()));
  const fields = left.map((c) => "a." + identifier(c.name));
  for (const c of right) {
    let name = c.name;
    while (names.has(name.toLowerCase())) name = "right_" + name;
    names.add(name.toLowerCase());
    fields.push("b." + identifier(c.name) + " AS " + identifier(name));
  }
  const on = node.keys.map(([a, b]) => "a." + identifier(a) + " = b." + identifier(b)).join(" AND ");
  return (
    "SELECT " +
    fields.join(", ") +
    "\nFROM " +
    identifier(node.inputs[0]) +
    " a\n" +
    how +
    " JOIN " +
    identifier(node.inputs[1]) +
    " b ON " +
    on
  );
}
