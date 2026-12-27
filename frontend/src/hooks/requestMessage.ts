const detailedInstruction = '\n\n请先核对业务事实，再分步骤说明结果和下一步；涉及修改时先准备提案，等待我确认。'
const conciseInstruction = '\n\n请简明回答，优先给出结果和下一步。涉及修改时先准备提案，等待我确认。'
// Display compatibility for runs created before response_mode was a separate field.
export function visibleRequestMessage(message: string) {
  for (const instruction of [detailedInstruction, conciseInstruction]) if (message.endsWith(instruction)) return message.slice(0, -instruction.length)
  return message
}
