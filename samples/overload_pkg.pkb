CREATE OR REPLACE PACKAGE BODY overload_pkg AS

    -- Overloaded by argument count: 1 vs 2 params.
    FUNCTION add_it(p_a IN NUMBER) RETURN NUMBER IS
    BEGIN
        RETURN p_a;
    END add_it;

    FUNCTION add_it(p_a IN NUMBER, p_b IN NUMBER) RETURN NUMBER IS
    BEGIN
        RETURN p_a + p_b;
    END add_it;

    PROCEDURE run IS
        v NUMBER;
    BEGIN
        v := add_it(1);        -- resolves to the 1-arg overload
        v := add_it(10, 20);   -- resolves to the 2-arg overload
    END run;

END overload_pkg;
/
