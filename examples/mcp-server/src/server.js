import express from "express";
import { createMcpHandler, McpServer } from "@modelcontextprotocol/server";
import { toNodeHandler } from "@modelcontextprotocol/node";
import { z } from "zod";
import { data, money, normalize } from "./data.js";

const portArg = process.argv.find((arg) => arg.startsWith("--port="))?.slice("--port=".length);
const PORT = Number(process.env.PORT || portArg || 9999);
const HOST = process.env.HOST || "0.0.0.0";
const MCP_PATH = process.env.MCP_PATH || "/mcp";
const REQUIRED_TOKEN = process.env.MCP_TOKEN || process.argv.find((arg) => arg.startsWith("--token="))?.slice("--token=".length) || "test-secret";
const DEFAULT_LIMIT = 10;
const MAX_LIMIT = 25;

function requireBearerToken(req, res, next) {
  if (!REQUIRED_TOKEN) {
    next();
    return;
  }

  const expected = `Bearer ${REQUIRED_TOKEN}`;
  if (req.get("authorization") !== expected) {
    res.status(401).json({ error: "Unauthorized" });
    return;
  }
  next();
}

function createMcpServer() {
  const server = new McpServer({
    name: "orbit-business-sample",
    version: "0.1.0"
  });

  server.registerTool(
    "list_customers",
    {
      description: "List synthetic customers with useful CRM fields. Filter by region, segment, industry, owner, health score, or ARR.",
      inputSchema: z.object({
        region: z.string().optional().describe("Case-insensitive region filter, for example North America, EMEA, APAC, LATAM."),
        segment: z.string().optional().describe("Case-insensitive segment filter: SMB, Mid-Market, or Enterprise."),
        industry: z.string().optional().describe("Case-insensitive industry filter."),
        owner: z.string().optional().describe("Case-insensitive account owner filter."),
        minHealthScore: z.number().int().min(0).max(100).optional(),
        minArr: z.number().int().min(0).optional().describe("Minimum annual recurring revenue in USD."),
        limit: z.coerce.number().int().optional().describe("Maximum number of customers to return. Values above 25 are clamped to 25.")
      })
    },
    async ({ region, segment, industry, owner, minHealthScore, minArr, limit }) => {
      const resultLimit = clampLimit(limit);
      const rows = data.customers
        .filter((customer) => !region || normalize(customer.region) === normalize(region))
        .filter((customer) => !segment || normalize(customer.segment) === normalize(segment))
        .filter((customer) => !industry || normalize(customer.industry) === normalize(industry))
        .filter((customer) => !owner || normalize(customer.owner).includes(normalize(owner)))
        .filter((customer) => minHealthScore == null || customer.healthScore >= minHealthScore)
        .filter((customer) => minArr == null || customer.annualRecurringRevenue >= minArr)
        .sort((a, b) => b.annualRecurringRevenue - a.annualRecurringRevenue)
        .slice(0, resultLimit)
        .map((customer) => ({
          id: customer.id,
          name: customer.name,
          region: customer.region,
          segment: customer.segment,
          industry: customer.industry,
          owner: customer.owner,
          arr: money(customer.annualRecurringRevenue),
          healthScore: customer.healthScore,
          renewalDate: customer.renewalDate,
          openSupportCases: customer.openSupportCases
        }));

      return textResult({ count: rows.length, customers: rows });
    }
  );

  server.registerTool(
    "get_customer_health",
    {
      description: "Get a detailed health snapshot for one synthetic customer, including risk signals and related open opportunities.",
      inputSchema: z.object({
        customerId: z.string().describe("Customer id returned by list_customers, for example cus_0007.")
      })
    },
    async ({ customerId }) => {
      const customer = data.customers.find((row) => row.id === customerId);
      if (!customer) {
        return textResult({ error: `Customer '${customerId}' was not found.` }, true);
      }

      const opportunities = data.opportunities
        .filter((opportunity) => opportunity.customerId === customer.id)
        .sort((a, b) => b.weightedAmount - a.weightedAmount)
        .slice(0, 5);

      return textResult({
        customer,
        annualRecurringRevenueFormatted: money(customer.annualRecurringRevenue),
        opportunities: opportunities.map(formatOpportunity),
        recommendedAttention: customer.healthScore < 60 || customer.riskSignals.length >= 2
          ? "High"
          : customer.healthScore < 75
            ? "Medium"
            : "Normal"
      });
    }
  );

  server.registerTool(
    "search_opportunities",
    {
      description: "Search synthetic sales opportunities by stage, region, owner, value, or close date.",
      inputSchema: z.object({
        stage: z.string().optional().describe("Case-insensitive stage, for example Proposal or Negotiation."),
        region: z.string().optional(),
        owner: z.string().optional(),
        minAmount: z.number().int().min(0).optional(),
        closeBefore: z.string().optional().describe("ISO date string, for example 2026-09-30."),
        limit: z.coerce.number().int().optional().describe("Maximum number of opportunities to return. Values above 25 are clamped to 25.")
      })
    },
    async ({ stage, region, owner, minAmount, closeBefore, limit }) => {
      const resultLimit = clampLimit(limit);
      const rows = data.opportunities
        .filter((opportunity) => !stage || normalize(opportunity.stage) === normalize(stage))
        .filter((opportunity) => !region || normalize(opportunity.region) === normalize(region))
        .filter((opportunity) => !owner || normalize(opportunity.owner).includes(normalize(owner)))
        .filter((opportunity) => minAmount == null || opportunity.amount >= minAmount)
        .filter((opportunity) => !closeBefore || opportunity.closeDate <= closeBefore)
        .sort((a, b) => b.weightedAmount - a.weightedAmount)
        .slice(0, resultLimit)
        .map(formatOpportunity);

      return textResult({ count: rows.length, opportunities: rows });
    }
  );

  server.registerTool(
    "summarize_pipeline",
    {
      description: "Summarize synthetic revenue pipeline by region, segment, and stage.",
      inputSchema: z.object({
        region: z.string().optional(),
        segment: z.string().optional(),
        includeClosed: z.boolean().default(false)
      })
    },
    async ({ region, segment, includeClosed }) => {
      const rows = data.opportunities
        .filter((opportunity) => includeClosed || !opportunity.stage.startsWith("Closed"))
        .filter((opportunity) => !region || normalize(opportunity.region) === normalize(region))
        .filter((opportunity) => !segment || normalize(opportunity.segment) === normalize(segment));

      const byStage = groupSum(rows, "stage");
      const byRegion = groupSum(rows, "region");
      const totalAmount = rows.reduce((sum, row) => sum + row.amount, 0);
      const weightedAmount = rows.reduce((sum, row) => sum + row.weightedAmount, 0);

      return textResult({
        filters: { region: region || "all", segment: segment || "all", includeClosed },
        opportunityCount: rows.length,
        totalPipeline: money(totalAmount),
        weightedPipeline: money(weightedAmount),
        byStage,
        byRegion
      });
    }
  );

  server.registerTool(
    "build_account_plan",
    {
      description: "Build a short account follow-up plan for a customer and business objective.",
      inputSchema: z.object({
        customerId: z.string(),
        objective: z.string().describe("Example: renewal save, executive expansion, support escalation, procurement follow-up.")
      })
    },
    async ({ customerId, objective }) => {
      const customer = data.customers.find((row) => row.id === customerId);
      if (!customer) {
        return textResult({ error: `Customer '${customerId}' was not found.` }, true);
      }

      return textResult({
        customer: {
          id: customer.id,
          name: customer.name,
          owner: customer.owner,
          primaryContact: customer.primaryContact,
          healthScore: customer.healthScore,
          renewalDate: customer.renewalDate
        },
        objective,
        plan: [
          `Confirm ${objective} success criteria with ${customer.primaryContact.name}.`,
          `Review health score ${customer.healthScore} and address ${customer.openSupportCases} open support case(s).`,
          `Prepare an executive summary covering ARR ${money(customer.annualRecurringRevenue)}, active seats, and renewal timeline.`,
          customer.riskSignals.length
            ? `Mitigate risk signals: ${customer.riskSignals.join(", ")}.`
            : "Identify one expansion or adoption metric to create a proactive next step."
        ],
        nextMeetingAgenda: [
          "Business outcome recap",
          "Current risks and blockers",
          "Commercial timeline",
          "Owners and dates for next actions"
        ]
      });
    }
  );

  server.registerTool(
    "get_product_telemetry",
    {
      description: "Get detailed product adoption metrics, seat utilization, and inactivity risks for a customer.",
      inputSchema: z.object({
        customerId: z.string().describe("Customer ID, e.g. cus_0007.")
      })
    },
    async ({ customerId }) => {
      const customer = data.customers.find((c) => c.id === customerId);
      if (!customer) {
        return textResult({ error: `Customer '${customerId}' was not found.` }, true);
      }

      const utilizationPct = Math.round((customer.activeSeats / customer.purchasedSeats) * 100);
      const assignmentPct = Math.round((customer.assignedSeats / customer.purchasedSeats) * 100);
      const unassignedSeats = customer.purchasedSeats - customer.assignedSeats;

      return textResult({
        customerId: customer.id,
        customerName: customer.name,
        seats: {
          purchased: customer.purchasedSeats,
          assigned: customer.assignedSeats,
          activeWeekly: customer.activeSeats,
          unassigned: unassignedSeats,
          assignmentRatePct: assignmentPct,
          utilizationRatePct: utilizationPct
        },
        healthStatus: utilizationPct < 50 ? "At Risk - Severe Underutilization" : utilizationPct < 70 ? "Needs Adoption Push" : "Healthy Adoption",
        telemetryAlerts: customer.riskSignals.concat(
          utilizationPct < 50 ? ["License seat utilization is under 50%"] : []
        )
      });
    }
  );

  server.registerTool(
    "list_support_tickets",
    {
      description: "List and filter customer support tickets by customer ID, region, owner, priority, status, or SLA breach status.",
      inputSchema: z.object({
        customerId: z.string().optional().describe("Filter by specific customer ID."),
        region: z.string().optional().describe("Filter by region (e.g. North America, EMEA)."),
        owner: z.string().optional().describe("Filter by account owner name."),
        priority: z.string().optional().describe("Filter priority: P1 - Critical, P2 - High, P3 - Medium, or P4 - Low."),
        status: z.string().optional().describe("Filter status: open, in_progress, or resolved."),
        slaBreachedOnly: z.boolean().optional().describe("Set true to only return SLA breached tickets."),
        limit: z.coerce.number().int().optional().describe("Maximum tickets to return (max 25).")
      })
    },
    async ({ customerId, region, owner, priority, status, slaBreachedOnly, limit }) => {
      const resultLimit = clampLimit(limit);
      const rows = data.supportTickets
        .filter((t) => !customerId || t.customerId === customerId)
        .filter((t) => !region || normalize(t.region) === normalize(region))
        .filter((t) => !owner || normalize(t.owner).includes(normalize(owner)))
        .filter((t) => !priority || normalize(t.priority).includes(normalize(priority)))
        .filter((t) => !status || normalize(t.status) === normalize(status))
        .filter((t) => !slaBreachedOnly || t.slaBreached === true)
        .slice(0, resultLimit);

      return textResult({ count: rows.length, tickets: rows });
    }
  );

  server.registerTool(
    "get_support_ticket",
    {
      description: "Get one synthetic support ticket by id. Use this to read a ticket before updating or deleting it.",
      inputSchema: z.object({
        ticketId: z.string().describe("Support ticket id returned by list_support_tickets, for example tkt_0001.")
      })
    },
    async ({ ticketId }) => {
      const ticket = data.supportTickets.find((row) => row.id === ticketId);
      if (!ticket) {
        return textResult({ error: `Support ticket '${ticketId}' was not found.` }, true);
      }

      return textResult({ ticket });
    }
  );

  server.registerTool(
    "create_support_ticket",
    {
      description: "Create a synthetic support ticket for an existing customer. Returns the new ticket, including its server-assigned id. This changes only the sample server's in-memory data.",
      inputSchema: z.object({
        customerId: z.string().describe("Customer id to create the ticket for, for example cus_0007."),
        subject: z.string().trim().min(1).max(300).describe("A concise description of the support issue."),
        priority: z.enum(["P1 - Critical", "P2 - High", "P3 - Medium", "P4 - Low"]).default("P3 - Medium"),
        status: z.enum(["open", "in_progress", "resolved"]).default("open"),
        slaBreached: z.boolean().default(false).describe("Whether this ticket has already breached its SLA.")
      })
    },
    async ({ customerId, subject, priority, status, slaBreached }) => {
      const customer = data.customers.find((row) => row.id === customerId);
      if (!customer) {
        return textResult({ error: `Customer '${customerId}' was not found.` }, true);
      }

      const ticket = {
        id: nextSupportTicketId(),
        customerId: customer.id,
        customerName: customer.name,
        region: customer.region,
        owner: customer.owner,
        priority,
        status,
        subject,
        slaBreached,
        createdAt: new Date().toISOString().slice(0, 10),
        resolutionDays: status === "resolved" ? 0 : null
      };
      data.supportTickets.push(ticket);

      return textResult({ created: true, ticket });
    }
  );

  server.registerTool(
    "update_support_ticket",
    {
      description: "Update the mutable fields of a synthetic support ticket. Read the ticket first when the current state matters. This changes only the sample server's in-memory data.",
      inputSchema: z.object({
        ticketId: z.string().describe("Support ticket id to update, for example tkt_0001."),
        subject: z.string().trim().min(1).max(300).optional(),
        priority: z.enum(["P1 - Critical", "P2 - High", "P3 - Medium", "P4 - Low"]).optional(),
        status: z.enum(["open", "in_progress", "resolved"]).optional(),
        slaBreached: z.boolean().optional()
      })
    },
    async ({ ticketId, subject, priority, status, slaBreached }) => {
      const ticket = data.supportTickets.find((row) => row.id === ticketId);
      if (!ticket) {
        return textResult({ error: `Support ticket '${ticketId}' was not found.` }, true);
      }
      if (subject === undefined && priority === undefined && status === undefined && slaBreached === undefined) {
        return textResult({ error: "Provide at least one field to update: subject, priority, status, or slaBreached." }, true);
      }

      if (subject !== undefined) ticket.subject = subject;
      if (priority !== undefined) ticket.priority = priority;
      if (status !== undefined) {
        ticket.status = status;
        ticket.resolutionDays = status === "resolved" ? ticket.resolutionDays ?? 0 : null;
      }
      if (slaBreached !== undefined) ticket.slaBreached = slaBreached;

      return textResult({ updated: true, ticket });
    }
  );

  server.registerTool(
    "delete_support_ticket",
    {
      description: "Permanently delete one synthetic support ticket by id. Use only after the user has clearly requested removal; this changes only the sample server's in-memory data.",
      inputSchema: z.object({
        ticketId: z.string().describe("Support ticket id to delete, for example tkt_0001.")
      })
    },
    async ({ ticketId }) => {
      const ticketIndex = data.supportTickets.findIndex((row) => row.id === ticketId);
      if (ticketIndex === -1) {
        return textResult({ error: `Support ticket '${ticketId}' was not found.` }, true);
      }

      const [deletedTicket] = data.supportTickets.splice(ticketIndex, 1);
      return textResult({ deleted: true, ticket: deletedTicket });
    }
  );

  server.registerTool(
    "simulate_churn_risk_scenario",
    {
      description: "Run hypothetical churn & ARR impact simulations based on current health score, seat utilization, and support escalations.",
      inputSchema: z.object({
        customerId: z.string().describe("Customer ID to model."),
        arrImpactPct: z.number().min(0).max(100).optional().default(100).describe("Percentage of ARR affected if renewed at risk (0-100%).")
      })
    },
    async ({ customerId, arrImpactPct }) => {
      const customer = data.customers.find((c) => c.id === customerId);
      if (!customer) {
        return textResult({ error: `Customer '${customerId}' was not found.` }, true);
      }

      const tickets = data.supportTickets.filter((t) => t.customerId === customerId && t.status !== "resolved");
      const criticalTickets = tickets.filter((t) => t.priority.startsWith("P1") || t.priority.startsWith("P2"));
      const utilizationPct = Math.round((customer.activeSeats / customer.purchasedSeats) * 100);

      let baseRiskPoints = 100 - customer.healthScore;
      if (criticalTickets.length > 0) baseRiskPoints += criticalTickets.length * 15;
      if (utilizationPct < 50) baseRiskPoints += 20;

      const churnProbabilityPct = Math.min(Math.max(baseRiskPoints, 5), 95);
      const estimatedArrAtRisk = Math.round(customer.annualRecurringRevenue * (arrImpactPct / 100) * (churnProbabilityPct / 100));

      return textResult({
        customerId: customer.id,
        customerName: customer.name,
        currentArr: money(customer.annualRecurringRevenue),
        healthScore: customer.healthScore,
        openEscalationsCount: criticalTickets.length,
        utilizationPct: `${utilizationPct}%`,
        simulationResults: {
          churnProbabilityPct: `${churnProbabilityPct}%`,
          estimatedArrAtRisk: money(estimatedArrAtRisk),
          riskCategory: churnProbabilityPct > 60 ? "High Churn Danger" : churnProbabilityPct > 30 ? "Moderate Renewal Risk" : "Low Risk",
          keyDrivers: [
            customer.healthScore < 60 ? `Low health score (${customer.healthScore})` : null,
            criticalTickets.length > 0 ? `${criticalTickets.length} open P1/P2 support escalations` : null,
            utilizationPct < 50 ? `Severe underutilization (${utilizationPct}% active)` : null
          ].filter(Boolean)
        }
      });
    }
  );

  server.registerTool(
    "get_sales_rep_performance",
    {
      description: "Get quota attainment, active pipeline health, and support ticket burden for account representatives.",
      inputSchema: z.object({
        owner: z.string().optional().describe("Case-insensitive account owner filter.")
      })
    },
    async ({ owner }) => {
      const reps = data.salesReps
        .filter((rep) => !owner || normalize(rep.name).includes(normalize(owner)))
        .map((rep) => {
          const repTickets = data.supportTickets.filter((t) => normalize(t.owner).includes(normalize(rep.name)) && t.status !== "resolved");
          const slaBreachedCount = repTickets.filter((t) => t.slaBreached).length;
          return {
            name: rep.name,
            quota: money(rep.quota),
            closedWon: money(rep.closedWon),
            attainmentPct: `${rep.attainmentPct}%`,
            activePipeline: money(rep.activePipeline),
            dealCount: rep.dealCount,
            unresolvedSupportTickets: repTickets.length,
            slaBreachedTickets: slaBreachedCount
          };
        });

      return textResult({ count: reps.length, salesReps: reps });
    }
  );


  return server;
}

function textResult(payload, isError = false) {
  return {
    isError,
    content: [
      {
        type: "text",
        text: JSON.stringify(payload, null, 2)
      }
    ]
  };
}

function clampLimit(value) {
  if (value == null) {
    return DEFAULT_LIMIT;
  }
  return Math.min(Math.max(value, 1), MAX_LIMIT);
}

function nextSupportTicketId() {
  const highestId = data.supportTickets.reduce((highest, ticket) => {
    const numericId = Number(ticket.id.slice("tkt_".length));
    return Number.isInteger(numericId) ? Math.max(highest, numericId) : highest;
  }, 0);
  return `tkt_${String(highestId + 1).padStart(4, "0")}`;
}

function formatOpportunity(opportunity) {
  return {
    id: opportunity.id,
    name: opportunity.name,
    customerId: opportunity.customerId,
    customerName: opportunity.customerName,
    owner: opportunity.owner,
    region: opportunity.region,
    segment: opportunity.segment,
    stage: opportunity.stage,
    amount: money(opportunity.amount),
    probability: `${opportunity.probability}%`,
    weightedAmount: money(opportunity.weightedAmount),
    closeDate: opportunity.closeDate,
    nextStep: opportunity.nextStep
  };
}

function groupSum(rows, key) {
  return Object.fromEntries(
    Object.entries(
      rows.reduce((acc, row) => {
        acc[row[key]] ??= { count: 0, totalAmount: 0, weightedAmount: 0 };
        acc[row[key]].count += 1;
        acc[row[key]].totalAmount += row.amount;
        acc[row[key]].weightedAmount += row.weightedAmount;
        return acc;
      }, {})
    ).map(([name, value]) => [
      name,
      {
        count: value.count,
        totalPipeline: money(value.totalAmount),
        weightedPipeline: money(value.weightedAmount)
      }
    ])
  );
}

const app = express();
app.use(express.json({ limit: "1mb" }));

app.get("/health", (_req, res) => {
  res.json({
    ok: true,
    name: "orbit-business-sample",
    transport: "streamable-http",
    mcpPath: MCP_PATH,
    auth: REQUIRED_TOKEN ? "bearer-required" : "disabled"
  });
});

// One handler serves both protocol eras from the same tool definitions:
// MCP 2026-07-28 (server/discover, per-request _meta) natively, and 2025-era
// clients (initialize) through the SDK's stateless legacy fallback. Each
// request gets a fresh McpServer from createMcpServer.
const mcpHandler = createMcpHandler(createMcpServer, {
  onerror: (error) => console.error("[mcp-server] request failed", error)
});
const nodeMcpHandler = toNodeHandler(mcpHandler);

app.all(MCP_PATH, requireBearerToken, (req, res) => nodeMcpHandler(req, res, req.body));

const httpServer = app.listen(PORT, HOST, () => {
  console.log(`[mcp-server] listening on http://${HOST}:${PORT}${MCP_PATH}`);
  if (REQUIRED_TOKEN) {
    console.log("[mcp-server] requiring Authorization: Bearer <token>");
  }
});

httpServer.on("error", (error) => {
  console.error(`[mcp-server] failed to listen on ${HOST}:${PORT}: ${error.message}`);
  process.exitCode = 1;
});

// Close the MCP handler first: it ends open 2026-07-28 streams (such as a
// client's subscriptions/listen for tool-list changes), which otherwise stay
// open until the client disconnects and keep httpServer.close() waiting.
for (const signal of ["SIGINT", "SIGTERM"]) {
  process.on(signal, async () => {
    await mcpHandler.close();
    httpServer.close(() => {
      process.exit(0);
    });
  });
}
