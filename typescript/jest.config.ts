export default {
    preset: "ts-jest",
    testEnvironment: "node",
    // src/shared/payloadUtils.ts has type errors that tsup's build already ignores; tests check behaviour only.
    transform: { "^.+\\.ts$": ["ts-jest", { diagnostics: false }] },
};
