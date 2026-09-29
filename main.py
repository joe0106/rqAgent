from dotenv import load_dotenv
from agent.runner import run_graph

def main():
    load_dotenv()
    print("--- starting rqagent ---")
    run_graph()
    

if __name__ == "__main__":
    main()
