// Headless test fixture only. Desktop already manages registered workspaces.
export const name = 'pem-test-workspace'
export const inject = ['workspaceRegistry']
export async function apply(ctx) {
  const cwd = process.env.PEM_TEST_WORK
  if (cwd && !await ctx.workspaceRegistry.resolveByPath(cwd)) await ctx.workspaceRegistry.create(cwd)
}
