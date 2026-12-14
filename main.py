import os
from gui import DektakApp


def main():
    base_dir = os.path.dirname(os.path.abspath(__file__))
    app = DektakApp(base_dir=base_dir)
    app.mainloop()


if __name__ == "__main__":
    main()
