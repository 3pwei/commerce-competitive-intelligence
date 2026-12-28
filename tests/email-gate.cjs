const assert = require("node:assert/strict");
const {nodes} = require("../n8n/workflows/competitive-intelligence-live-prices.json");
const params = name => nodes.find(n => n.name === name).parameters;
const run = (name, input, previous) => new Function("$json", "$", params(name).jsCode)(
  input, () => ({first: () => ({json: previous})})
)[0].json;
const review = (options, status = "partial", count = 1) => run(
  "Review Price Report",
  {stdout: JSON.stringify({mode:"live-prices", status, prices:Array(count).fill({})})},
  options
);
const defaults = Object.fromEntries(params("Select Demo Options").assignments.assignments.map(
  field => [field.name, field.value]
));
assert.equal(defaults.allowPartialEmail, false);
assert.equal(review(defaults).deliveryStatus, "preview");
const send = {recipient:"qa@example.invalid", dryRun:false, sendEmail:true};
assert.equal(review(send).deliveryStatus, "blocked");
assert.equal(review(send, "comparison", 2).maySendEmail, true);
assert.equal(review(send, "comparison", 1).maySendEmail, false);
const optIn = {...send, allowPartialEmail:true};
for (const overrides of [{dryRun:true},{sendEmail:false},{allowPartialEmail:"true"}]) {
  assert.equal(review({...optIn,...overrides}).maySendEmail, false);
}
assert.throws(() => review({...optIn, recipient:""}));
assert.throws(() => review(optIn, "partial", 0));
assert.equal(review(optIn).maySendEmail, true);
assert.throws(() => run("Price Summary", {}, review(optIn)));
assert.equal(run("Price Summary", {id:"mock"}, review(optIn)).gmailMessageId, "mock");
assert.equal(run("Price Summary", {}, review(defaults)).emailSent, false);
