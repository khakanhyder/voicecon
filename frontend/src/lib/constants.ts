export const API_BASE = process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000'

export const API_ENDPOINTS = {
  // Auth
  AUTH_REGISTER: `${API_BASE}/api/v1/auth/register`,
  AUTH_LOGIN: `${API_BASE}/api/v1/auth/login`,
  AUTH_REFRESH: `${API_BASE}/api/v1/auth/refresh`,
  AUTH_LOGOUT: `${API_BASE}/api/v1/auth/logout`,

  // Agents
  AGENTS: `${API_BASE}/api/v1/agents`,
  AGENT_STATS: `${API_BASE}/api/v1/agents/stats`,
  AGENT: (id: string) => `${API_BASE}/api/v1/agents/${id}`,

  // Voice library
  VOICES: `${API_BASE}/api/v1/voices`,
  VOICE_PREVIEW: `${API_BASE}/api/v1/voices/preview`,
  CUSTOM_VOICES: `${API_BASE}/api/v1/voices/custom`,
  CUSTOM_VOICE_CHECK: `${API_BASE}/api/v1/voices/custom/check`,
  CUSTOM_VOICE: (id: string) => `${API_BASE}/api/v1/voices/custom/${id}`,

  // Calls
  CALLS: `${API_BASE}/api/v1/calls`,
  CALL: (id: string) => `${API_BASE}/api/v1/calls/${id}`,
  CALL_STATS: `${API_BASE}/api/v1/calls/stats`,
  CALL_EXPORT: `${API_BASE}/api/v1/calls/export`,
  CALL_CONTACTS: `${API_BASE}/api/v1/calls/contacts`,
  CALL_CONTACT_CALLS: (number: string) => `${API_BASE}/api/v1/calls/contacts/${encodeURIComponent(number)}/calls`,

  // Phone Numbers
  PHONE_NUMBERS: `${API_BASE}/api/v1/phone-numbers`,
  PHONE_NUMBER: (id: string) => `${API_BASE}/api/v1/phone-numbers/${id}`,
  PHONE_NUMBERS_SEARCH: `${API_BASE}/api/v1/phone-numbers/search`,
  PHONE_NUMBERS_PROVISION: `${API_BASE}/api/v1/phone-numbers/provision`,
  PHONE_NUMBERS_PROVIDERS: `${API_BASE}/api/v1/phone-numbers/providers`,
  PHONE_NUMBERS_PURCHASE_OPTIONS: `${API_BASE}/api/v1/phone-numbers/purchase-options`,
  PHONE_NUMBERS_OWN: `${API_BASE}/api/v1/phone-numbers/own-numbers`,
  PHONE_NUMBERS_IMPORT: `${API_BASE}/api/v1/phone-numbers/import`,

  // Integrations
  INTEGRATIONS: `${API_BASE}/api/v1/integrations`,
  INTEGRATION: (id: string) => `${API_BASE}/api/v1/integrations/${id}`,
  INTEGRATION_CONNECTORS: `${API_BASE}/api/v1/integrations/connectors`,
  INTEGRATION_CONNECTIONS: `${API_BASE}/api/v1/integrations/connections`,
  INTEGRATION_CONNECTION: (id: string) => `${API_BASE}/api/v1/integrations/connections/${id}`,
  INTEGRATION_CONNECTION_TEST: (id: string) => `${API_BASE}/api/v1/integrations/connections/${id}/test`,
  INTEGRATION_CONNECTION_ACTIONS: (id: string) => `${API_BASE}/api/v1/integrations/connections/${id}/actions`,
  INTEGRATION_CHANGES: `${API_BASE}/api/v1/integrations/changes`,
  /** Things inside a connection an action can point at: lists, channels, calendars. */
  INTEGRATION_CONNECTION_RESOURCES: (id: string, kind: string) =>
    `${API_BASE}/api/v1/integrations/connections/${id}/resources/${kind}`,
  /** Turns a link the user pasted into the id the action needs. */
  INTEGRATION_CONNECTION_RESOURCE_FROM_URL: (id: string, kind: string) =>
    `${API_BASE}/api/v1/integrations/connections/${id}/resources/${kind}/from-url`,
  /** Where this connection sends things when a workflow leaves the field blank. */
  INTEGRATION_CONNECTION_DEFAULTS: (id: string) =>
    `${API_BASE}/api/v1/integrations/connections/${id}/defaults`,
  INTEGRATIONS_AVAILABLE_FOR_TOOLS: `${API_BASE}/api/v1/integrations/available-for-tools`,

  // Workflows
  // Knowledge base
  KNOWLEDGE_BASES: `${API_BASE}/api/v1/knowledge/knowledge-bases`,
  KNOWLEDGE_BASE: (id: string) => `${API_BASE}/api/v1/knowledge/knowledge-bases/${id}`,
  KNOWLEDGE_BASE_DOCUMENTS: (id: string) =>
    `${API_BASE}/api/v1/knowledge/knowledge-bases/${id}/documents`,
  KNOWLEDGE_DOCUMENT: (id: string) => `${API_BASE}/api/v1/knowledge/documents/${id}`,
  KNOWLEDGE_DOCUMENT_DOWNLOAD: (id: string) => `${API_BASE}/api/v1/knowledge/documents/${id}/download`,
  KNOWLEDGE_DOCUMENT_PREVIEW: (id: string) => `${API_BASE}/api/v1/knowledge/documents/${id}/preview`,
  KNOWLEDGE_DOCUMENTS: `${API_BASE}/api/v1/knowledge/documents`,
  KNOWLEDGE_UPLOAD: `${API_BASE}/api/v1/knowledge/documents/upload`,
  KNOWLEDGE_SEARCH: `${API_BASE}/api/v1/knowledge/search`,
  KNOWLEDGE_ASK: `${API_BASE}/api/v1/knowledge/ask`,
  AGENT_KNOWLEDGE_BASES: (agentId: string) =>
    `${API_BASE}/api/v1/knowledge/agents/${agentId}/knowledge-bases`,

  WORKFLOWS: `${API_BASE}/api/v1/workflows`,
  WORKFLOW: (id: string) => `${API_BASE}/api/v1/workflows/${id}`,
  WORKFLOW_EXECUTE: (id: string) => `${API_BASE}/api/v1/workflows/${id}/execute`,
  WORKFLOW_EXECUTIONS: (id: string) => `${API_BASE}/api/v1/workflows/${id}/executions`,
  WORKFLOW_VALIDATE: (id: string) => `${API_BASE}/api/v1/workflows/${id}/validate`,
  // Public: the URL an external system posts to in order to fire a
  // webhook-triggered workflow. Shown to the user, not called by the app.
  WORKFLOW_WEBHOOK: (key: string) => `${API_BASE}/api/v1/workflows/webhook/${key}`,

  // Workflow templates ("Start from a template" on the New Workflow page). The
  // path still says marketplace; it is the API's name for the template catalogue.
  WORKFLOW_TEMPLATES: `${API_BASE}/api/v1/marketplace/templates/workflows`,
  WORKFLOW_TEMPLATE_INSTALL: (slug: string) =>
    `${API_BASE}/api/v1/marketplace/templates/workflows/${slug}/install`,

  // Analytics
  ANALYTICS: `${API_BASE}/api/v1/analytics`,

  // Billing
  BILLING_PLANS: `${API_BASE}/api/v1/billing/plans`,
  BILLING_SUBSCRIPTION: `${API_BASE}/api/v1/billing/subscription`,
  BILLING_USAGE: `${API_BASE}/api/v1/billing/usage`,
  BILLING_INVOICES: `${API_BASE}/api/v1/billing/invoices`,
  BILLING_CONFIG: `${API_BASE}/api/v1/billing/config`,
  BILLING_TRIAL: `${API_BASE}/api/v1/billing/trial`,
  BILLING_CHECKOUT: `${API_BASE}/api/v1/billing/checkout`,
  BILLING_CHECKOUT_CONFIRM: `${API_BASE}/api/v1/billing/checkout/confirm`,
  BILLING_CHECKOUT_SESSION: `${API_BASE}/api/v1/billing/checkout-session`,
  BILLING_CHECKOUT_STATUS: (id: string) => `${API_BASE}/api/v1/billing/checkout-session/${encodeURIComponent(id)}`,
  BILLING_PORTAL: `${API_BASE}/api/v1/billing/portal`,
  BILLING_COUPON: `${API_BASE}/api/v1/billing/coupon`,
  BILLING_COUPON_APPLY: `${API_BASE}/api/v1/billing/coupon/apply`,

  // Prepaid wallet (Pay As You Go)
  WALLET: `${API_BASE}/api/v1/billing/wallet`,
  WALLET_TRANSACTIONS: `${API_BASE}/api/v1/billing/wallet/transactions`,
  WALLET_TOPUP: `${API_BASE}/api/v1/billing/wallet/topup`,
  WALLET_TOPUP_CONFIRM: `${API_BASE}/api/v1/billing/wallet/topup/confirm`,
  WALLET_TOPUP_SESSION: `${API_BASE}/api/v1/billing/wallet/topup-session`,
  WALLET_TOPUP_STATUS: (id: string) =>
    `${API_BASE}/api/v1/billing/wallet/topup-session/${encodeURIComponent(id)}`,
  WALLET_AUTO_RECHARGE: `${API_BASE}/api/v1/billing/wallet/auto-recharge`,
  WALLET_CARD: `${API_BASE}/api/v1/billing/wallet/card`,
  WALLET_CARD_SETUP: `${API_BASE}/api/v1/billing/wallet/card/setup`,
  EMAIL_UNSUBSCRIBE: `${API_BASE}/api/v1/email/unsubscribe`,

  // Onboarding
  ONBOARDING_STATUS: `${API_BASE}/api/v1/onboarding/status`,
  ONBOARDING_COMPANY: `${API_BASE}/api/v1/onboarding/company`,

  // Profile / account
  USERS_ME: `${API_BASE}/api/v1/users/me`,
  USERS_ME_PASSWORD: `${API_BASE}/api/v1/users/me/change-password`,

  // Workspaces (multi-workspace switching)
  WORKSPACES: `${API_BASE}/api/v1/workspaces`,
  WORKSPACE_CURRENT: `${API_BASE}/api/v1/workspaces/current`,
  WORKSPACE_SWITCH: (id: string) => `${API_BASE}/api/v1/workspaces/${id}/switch`,
  WORKSPACE_LEAVE: `${API_BASE}/api/v1/workspaces/current/leave`,
  WORKSPACE_DELETE: `${API_BASE}/api/v1/workspaces/current`,

  // Team
  TEAM_MEMBERS: `${API_BASE}/api/v1/team/members`,
  TEAM_INVITE: `${API_BASE}/api/v1/team/invite`,
  TEAM_MEMBER: (id: string) => `${API_BASE}/api/v1/team/members/${id}`,
  TEAM_INVITATIONS: `${API_BASE}/api/v1/team/invitations`,
  TEAM_INVITATION: (id: string) => `${API_BASE}/api/v1/team/invitations/${id}`,
  TEAM_INVITATION_RESEND: (id: string) => `${API_BASE}/api/v1/team/invitations/${id}/resend`,

  // Invitations (public token-addressed)
  INVITATION: (token: string) => `${API_BASE}/api/v1/invitations/${token}`,
  INVITATION_ACCEPT: (token: string) => `${API_BASE}/api/v1/invitations/${token}/accept`,
  INVITATION_REJECT: (token: string) => `${API_BASE}/api/v1/invitations/${token}/reject`,

  // Notifications
  NOTIFICATIONS: `${API_BASE}/api/v1/notifications`,
  NOTIFICATIONS_UNREAD_COUNT: `${API_BASE}/api/v1/notifications/unread-count`,
  NOTIFICATION_READ: (id: string) => `${API_BASE}/api/v1/notifications/${id}/read`,
  NOTIFICATIONS_READ_ALL: `${API_BASE}/api/v1/notifications/read-all`,
  NOTIFICATION: (id: string) => `${API_BASE}/api/v1/notifications/${id}`,

  // API keys
  API_KEYS: `${API_BASE}/api/v1/api-keys`,
  API_KEY: (id: string) => `${API_BASE}/api/v1/api-keys/${id}`,
  API_KEY_REGENERATE: (id: string) => `${API_BASE}/api/v1/api-keys/${id}/regenerate`,
  API_KEY_SCOPES: `${API_BASE}/api/v1/api-keys/scopes`,

  // Tools
  TOOLS: `${API_BASE}/api/v1/tools`,
  TOOL: (id: string) => `${API_BASE}/api/v1/tools/${id}`,
  TOOL_TEST: (id: string) => `${API_BASE}/api/v1/tools/${id}/test`,
  AGENT_TOOLS: (agentId: string) => `${API_BASE}/api/v1/tools/agents/${agentId}/tools`,
  AGENT_TOOL: (agentId: string, toolId: string) => `${API_BASE}/api/v1/tools/agents/${agentId}/tools/${toolId}`,

  // Chat widget
  // Chatbot section (standalone chatbots, each linked to the agent that answers it)
  CHATBOTS: `${API_BASE}/api/v1/chat/chatbots`,
  CHATBOT: (id: string) => `${API_BASE}/api/v1/chat/chatbots/${id}`,
  CHATBOT_SESSIONS: (id: string) => `${API_BASE}/api/v1/chat/chatbots/${id}/sessions`,
  CHAT_SESSION_MESSAGES: (sessionId: string) => `${API_BASE}/api/v1/chat/sessions/${sessionId}/messages`,
  CHAT_SESSION_READ: (sessionId: string) => `${API_BASE}/api/v1/chat/sessions/${sessionId}/read`,

  // Health
  HEALTH: `${API_BASE}/health`,
} as const

/**
 * Trial length used in copy before a plan has loaded. The server is the
 * authority (`catalog.DEFAULT_TRIAL_DAYS`, surfaced as `plan.trial_days`) —
 * prefer that when a plan is in hand, and keep this in step with it.
 */
export const FREE_TRIAL_DAYS = 14

export const QUERY_KEYS = {
  AGENTS: ['agents'] as const,
  AGENT: (id: string) => ['agents', id] as const,
  CALLS: ['calls'] as const,
  CALL: (id: string) => ['calls', id] as const,
  CALL_STATS: ['calls', 'stats'] as const,
  PHONE_NUMBERS: ['phone-numbers'] as const,
  INTEGRATIONS: ['integrations'] as const,
  INTEGRATION: (slug: string) => ['integrations', slug] as const,
  WORKFLOWS: ['workflows'] as const,
  WORKFLOW: (id: string) => ['workflows', id] as const,
  ANALYTICS: ['analytics'] as const,
  USER: ['user'] as const,
  ME: ['me'] as const,
  BILLING_PLANS: ['billing', 'plans'] as const,
  ONBOARDING_STATUS: ['onboarding', 'status'] as const,
} as const
