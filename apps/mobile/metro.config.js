// Lets Metro bundle the shared TypeScript package that lives outside this app folder.
const path = require("path");
const { getDefaultConfig } = require("expo/metro-config");

const projectRoot = __dirname;
const sharedRoot = path.resolve(projectRoot, "../../packages/shared");

const config = getDefaultConfig(projectRoot);
config.watchFolders = [sharedRoot];
config.resolver.extraNodeModules = { "@dealpilot/shared": path.join(sharedRoot, "src") };
config.resolver.nodeModulesPaths = [path.join(projectRoot, "node_modules")];
module.exports = config;
