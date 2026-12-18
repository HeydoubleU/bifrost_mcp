## Bifrost MCP
This MCP server provides the client model tooling for Bifrost. This gives the model an environment it can more naturally see and interact with, which should lead to better results with less usage.

- **Does this interfere with Maya's native MCP?** No, both can run and be connected to a chat at the same time.
- **Can this be used for non-Bifrost tasks?** Yes, though there's no tooling for Maya generally, so it will be through plain python snippets. As of writing this, Maya's MCP is pretty bar bones, so I'd expect comparable results.
- **Use With Caution** This gives models the ability edit scenes, graphs, publish/edit/delete compounds. I'd suggest making a backup before telling it to mess with your scene or compound libraries.

## Setup
1. Copy `bifrost_mcp` to your maya scripts folder
2. Add `AMINO_ALWAYS_PRINT_ERRORS=1` to your `Maya.env`. This is crucial so the mcp can see errors produced by the graph.
3. Start the server, either through Maya's python command line or through your userSetup.py
```
import bifrost_mcp; bifrost_mcp.start()
```
4. Connect a client. After running `bifrost_mcp.start()` setup information will be printed to the script editor with paths filled in based on your environment.


## Usage Details
- **It can see your library,** nodes, their signature, and documentation. So it can make informed decisions about what to use and when. Document your own library's nodes to get the most of them, even if its just a brief description.

- **It sees the graph as 'code'.** This is easier for LLMs to understand vs parsing the graph directly. However, it's internal representation can become out of date if you make changes between prompts. It might notice, but let it know when you've made changes to be sure.

- **It sees sticky notes.** Notes summarizing what a compound or collection of nodes do can help save the model some effort, or use them to sketch out a graph and ask the model to implement it. **Note: It does not see backdrops** 

- **It can see the UI.** It can see the viewport to visually verifying the result of a graph. You can also tell it to capture the bifrost graph editor, if you want it to see the graph UI, or for example the parameter panel.

- **Split large graphs into compounds.** The model sees each compound as a 'file', the graph as a whole is a 'directory' of 'files'. It reads whatever seems relevant to the task. A well organized graph is less intensive for the model to read and understand.

- **The model is instructed to disable Async.** It expects a result right away, so Async just confuses it. I figured a simple and reliable solution was just to have it to disable async before interacting with a graph.

- **Sometimes it needs a nudge.** E.g. in one test it was trying to display point_color with float4 data when it needs to be float3. It sees the color is not showing, but setting point_color with float4 doesn't produce an error so its not obvious to the model what the issue is. In such cases it can take a while before it figures it out, so user intervention here and there goes a long way.

- **Compile errors are only visible to the model on Windows.** Bifrost prints these to the output window, which is Windows specific. They're still printed on other platforms I just don't have a means to test this.

### Additional commands
```
bifrost_mcp.start()        # start listening (port 7877)
bifrost_mcp.stop()         # stop listening
bifrost_mcp.status()       # listening or stopped
bifrost_mcp.print_setup()  # print the client setup commands again
bifrost_mcp.reload()       # reload all modules
```

### Port Override
The default port is 7877, you can override this via an environment variable on the client's side, not in Maya.
```
BIFROST_MCP_PORT=<port>
```
Then start the server using that port
```
bifrost_mcp.start(port=<port>)
```