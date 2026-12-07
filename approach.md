1\. End user is normal Indian with little to no tech expertise

2\. Consider the small shops (kirana shops) people have limited stocks for the limited items they have.

3\. Some might be large supermarkets that have their own brand name. So we need to cater them differently. We can look at gross Estimated\_Monthly\_Sales\_INR in the Retailer master for this.



\# APPROACH:

1\. We understand the requirements clearly

2\. We decide upon the tech stack

3\. We make decisions and then capture them in the ADRs

4\. We plan the architecture around it and also state down assumptions.

5\. We code the plan then test it / We follow test driven development.

6\. We see what all extra resources/API keys we need and workarounds

7\. We do the testing and demo

8\. We decide on how can we improve/maintain the product in future and note our plans.



\## Requirements

\-> **Problem statement: Build an AI-powered telecalling agent that can independently interact with a** 

**General Trade retailer, understand their requirements, recommend relevant Marico** 

**products and successfully capture an order through a natural voice conversation.**



**### Why an agent at the first place?**

1. Our agent is multilingual. It knows major Indian languages.

2\. It can interact with many retailers in a day. It has context for each of the indivisual retailers. A normal person might be overwhelmed with all this fuss at once.

3\. Always available.

4\. Its a context-aware agent with business understanding and also its customer centric.



More requiremnts in page 2-3 of PDF



\## **Flow**



**-> Retailer speak -> Speech to text   -> model  -> response   -> text to speech    ( SARVAM/BROWSER API  -> LLM/SLM  -> SARVAM)** 

1. Agent calls the retailer -> Greets the retailer -> starts converstation
2. Agent might ask about the state of the retailer inventory. The agent know about the retailers data from the purchase history for that retailer.
3. The agent first asks the user about his most purchased items /  items that he buys frequently. This is to capture the retailer attention for further conversations.

4\. There could be multiple conversations directions from this point onwards

&#x20;  that are mentioned in the Call\_Scenarios tables.



5\. The scenarios can become MCP tools here because we need different actions for them.







